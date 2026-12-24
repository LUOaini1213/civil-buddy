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
The reader may say less than a clause, never something else. A sentence with a word that turns, lifts or limits it - cannot,
neither, avoid, need not, unless, except, "not more than two high", "may be raised to 26 t only in writing", 不宜, 无需, 避开 -
gives no label, no number and no type unless that reading is sure; the sentence itself stands there, in quote marks, for a
person. No list of such words is complete, so a type and the delivery hours also need words the program knows: "40HQ containers
are out of the question" offers no 40HQ, "charges apply between 7 am and 10 am" gives no delivery hours. A limit belongs to what
holds the goods ("a stillage loaded with panels"), and a figure is a limit by a word of its own.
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
from functools import lru_cache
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
                         r"运输|装运|包装|装柜|装箱|交货|发货|到货|集装箱|货物|货|柜|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|卸车|(?:材料|构件|板块)的?进场", re.I)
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
_MASS_UNIT = (r"(kg|kgs|kilograms?|kilos?|(?:short|long|US)\s+tons?|tonnes?|tons?|metric\s+ton(?:ne)?s?|(?-i:MT)|te|t|"
              r"lbs?|pounds?|公斤|千克|吨)(?![A-Za-z])")
# numbers in words, as contracts write them: "one (1) tonne", "1 (one) tonne", "two tonnes", "one and a half tonnes", "贰（2）吨"
_ONES = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
                                    "eighteen nineteen".split())}
_TENS = {w: n * 10 for n, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUMBER_WORD = "(?:" + "|".join([*list(_ONES)[1:], *_TENS, "hundred", "thousand"]) + ")(?![A-Za-z])"
_NUMBER_WORDS = _NUMBER_WORD + r"(?:(?:\s+and\s+|\s+|-)" + _NUMBER_WORD + r"){0,6}"
_CN_CAPITALS = "零〇一二两三四五六七八九十百千壹贰叁肆伍陆柒捌玖拾佰仟"
_MASS_RE = re.compile(r"(?<![\d.,])" + _NUMBER + r"(?P<part>\s?[½¼¾])?(?:\s*[(（]\s*(?:" + _NUMBER_WORDS + r"(?:\s+and\s+an?\s+half)?|[" + _CN_CAPITALS
                      + r"]{1,6})\s*[)）])?\s*" + _MASS_UNIT.replace("(", "(?P<unit>", 1), re.I)
_WORD_MASS_RE = re.compile(
    r"(?:(?<![A-Za-z-])(?:(?P<words>" + _NUMBER_WORDS + r")(?P<half>\s+and\s+(?:an?|one)[\s-]half)?|(?P<part>half(?:\s+an?)?)|(?:(?<=than\s)|(?<=exceed\s))an?)|"
    r"(?P<bare>(?<!\d)(?<!\d\s)[½¼¾])|[" + _CN_CAPITALS + r"]{1,6}(?=\s*[(（]))\s*(?:[(（]\s*" + _NUMBER.replace("(", "(?P<digits>", 1) + r"\s*[)）]\s*)?"
    + _MASS_UNIT.replace("(", "(?P<unit>", 1), re.I)
_PARTS = {"½": 0.5, "¼": 0.25, "¾": 0.75}
# "1 1/2 tonnes", "1/2 tonne": the figure before the unit is no whole number
_FRACTION_RE = re.compile(r"(?:(?<![\d.,/])(\d{1,3})(?:\s+|\s*-\s*))?(?<![\d.,/])([13])\s*/\s*$")
# "二十二吨", "两吨半", "2.2万公斤"; not "数十吨", "一吨位", "百吨级"
_CN_MASS_RE = re.compile(r"(?<![几数上近第半\d零〇一二两三四五六七八九十百千万点.])([零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九]+)?|"
                         r"\d+(?:\.\d+)?[千万])\s*(吨|公斤|千克)(?![位级])")
_TONNES = ("t", "te", "tonne", "tonnes", "ton", "tons", "mt", "吨")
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
_CONTAINER_TERM_RE = re.compile(r"(?<![A-Za-z])(?:containers?|CTUs?|VGM|MGW)(?![A-Za-z])|集装箱|货柜|[每单各整]柜|柜重", re.I)
_MASS_WORD_RE = re.compile(r"(?<![A-Za-z])(?:weigh(?:s|t|ts|ed|ing)?|wts?\.?|gross|mass(?:es)?|payload|heav(?:y|ier|iest)|VGM|MGW|GVW|"
                           r"tonnage|loads?|loaded|laden|capacity|SWL)(?![A-Za-z])|重量|毛重|总重|限重|限载|载重|重", re.I)
_LIMIT_RE = re.compile(r"exceed|(?:not|no)\s+(?:be\s+)?(?:more|heavier|greater)\s+than|more\s+than|heavier\s+than|in\s+excess\s+of|"
                       r"(?<![A-Za-z])max(?:imum|\.)?(?![A-Za-z])|limit|restrict(?:ed|ion)|up\s+to|at\s+most|capacity|(?<![A-Za-z])(?:SWL|WLL|rated)(?![A-Za-z])|"
                       r"(?<![A-Za-z])(?:capped|(?:cap|ceiling)\s+of)(?![A-Za-z])|"
                       r"safe\s+working\s+load|"
                       r"≤|≦|<=|不(?:得|应|能|宜|可|许|准)?(?:超过|超出|大于|高于|多于|重于|超(?=\s*\d))|小于等于|以内|之内|(?<=[吨斤克])以下|控制在|限制在|"
                       r"最大(?!的?(?:构件|板块|单件|单元|件|板|尺寸))|最多|至多|限重|限载|限装|限值|上限|封顶|为限|超过|超出|大于|额定|限(?=\s*[\d一二两三四五六七八九十]{1,6}(?:\.\d+)?\s*(?:吨|公斤|千克|t|kg))", re.I)
# a plain comparison is a limit where it stands at the figure itself: "below 14 t", "less than 2 t", "24 t or less", "16吨及以下".
# Elsewhere "under", "over" and "less" are words like others ("under the supervision of", "in less than 14 days")
_LIMIT_BEFORE_RE = re.compile(r"(?:(?<![A-Za-z])(?:below|under|(?:be|stay|remain|keep|kept)\s+within|over|above|beyond|(?:less|lighter|lower)\s+than)|"
                              r"[<＜>＞]|小于|低于|少于|轻于|超|限(?:为|于|在)?)\s*"
                              r"(?:(?:a|the)\s+)?(?:(?:total|gross|combined|overall)\s+)?(?:(?:weight|mass|load)\s+of\s+)?$", re.I)
_LIMIT_AFTER_RE = re.compile(r"\s*(?:(?:gross|net|loaded|each)\s+)?(?:[,(（，]\s*)?(?:(?:and|or)\s+(?:below|under|less|lighter|lower|above|over|more|"
                             r"heavier)(?![A-Za-z])|"
                             r"max(?:imum|\.)?(?![A-Za-z])|at\s+most|(?:is|being|as)\s+(?:(?:the|a|an)\s+)?(?:absolute\s+|upper\s+)?(?:max|limit)|"
                             r"(?:(?:gross|weight|mass|load|lifting|rated|working|vehicle|container|stillage|crate|pallet|crane|truck|lorry|"
                             r"road)\s+){0,3}(?:limit|restriction|capacity|SWL|WLL)(?![A-Za-z])|"
                             r"(?:及|或)?以[上下]|[以之]?内(?![装部含的])|封顶|为限|为?上限)", re.I)
# "24 t per container, maximum"
_LIMIT_ALONE_RE = re.compile(r"[^,，;；.。()（）]{0,60}[,，(（]\s*(?:as\s+(?:a|the)\s+)?(?:max(?:imum|\.)?|at\s+most|or\s+less|最大|上限)\s*(?:[)）.。,，;；]|$)", re.I)
# "no more than 6 panels", "every rack takes up to four units": this limit word is spent on a count, not on the mass that follows
_FEW = "one two three four five six seven eight nine ten eleven twelve".split()
_COUNTED_RE = re.compile(
    r"(?:(?:no|not)\s+(?:be\s+)?more\s+than|more\s+than|exceed(?:ing|s)?|(?<![A-Za-z])max(?:imum|\.)?(?:\s+(?:number\s+)?of)?|up\s+to|at\s+most|limited\s+to)\s+"
    r"(?:\d{1,3}|" + "|".join(_FEW) + r")(?:\s*\(\s*\w{1,6}\s*\))?\s+(?:nos?\.?\s+(?:of\s+)?)?"
    r"(?!(?:kgs?|kilo\w*|tonnes?|tons?|metric|short|long|pounds?|lbs?|foot|feet|metres?|meters?|and|hundred|thousand)(?![A-Za-z]))(?=[A-Za-z]{3})|"
    r"(?:不(?:得|应|能|宜|可|许|准)?(?:超过|多于|大于)|最多|至多|限(?:放|装))[^。；;，,\d一二两三四五六七八九十]{0,6}(?:\d{1,3}|[一二两三四五六七八九十]{1,3})\s*(?=[块片件樘榀个只层架箱柜托])",
    re.I)
# where one part of a sentence ends and the next begins: a figure is a limit by the words of its own part
_BREAK_RE = re.compile(r",(?!\d{3})|[;，；、()（）]|(?<![A-Za-z])(?:and|but|while|whereas|which|whose|where|so)(?![A-Za-z])|以及|并|而|且", re.I)
# a part that states a mass and sets none ("Stillages weigh 250 kg", "the stillages are 250 kg each"), one that only goes on with
# the part before it ("... , is 24 t", "and for each crate is 2 t"), and the mass of the empty thing ("tare 250 kg", "自重200公斤")
_STATES_RE = re.compile(r"\S\s+(?:is|are|was|were|has|have|having|being)(?![A-Za-z])|(?<![A-Za-z])(?:weigh(?:s|ed|ing)?|approx\w*|about|"
                        r"circa)(?![A-Za-z])|约|大约|单重|各重|(?<![总毛载限])重\s*$", re.I)
_WEIGHS_ABOUT_RE = re.compile(r"(?<!may )(?<!shall )(?<!must )(?<!can )(?<!to )(?<![A-Za-z])weighs?\s+(?:up\s+to|between|from)\s*$", re.I)
_GOES_ON_RE = re.compile(r"\s*(?:is|are|shall|must|will|to|be|for|per|of|in|on|=|:|：|为|应|不)(?![A-Za-z])", re.I)
_EMPTY_RE = re.compile(r"(?<![A-Za-z])(?:tare|empty|unladen|self[\s-]weight|own\s+(?:weight|mass))(?![A-Za-z])|自重|皮重|空重", re.I)
# ... which a limit may count or leave out: "the weight including the container tare shall not exceed", "含箱体自重不得超过"
_COUNTS_EMPTY_RE = re.compile(
    r"(?<![A-Za-z])(?:includ\w+|incl\.?|inclusive\s+of|exclud\w+|excl\.?|exclusive\s+of|plus|and|with|without|before|net\s+of|not\s+counting)\s+(?:[\w'’]+\s+){0,3}?"
    r"(?:tare|self[\s-]weight|(?:own|empty)\s+(?:weight|mass|container|box|stillage))(?:\s+(?:weight|mass))?(?![A-Za-z])(?!\s*(?:of|is|=|:|about|approx\w*)?\s*$)|"
    r"(?:含|连|计|加上?|包括|包含|除去?|扣除|扣减)[^，,。；;\d]{0,6}?(?:自重|皮重|空重)(?!\s*[为是约:：]?\s*$)", re.I)
# "over 10 t", "16 t and above", "10吨以上": what follows is said of everything heavier
_OVER_KG = (r"(?<![A-Za-z])(?:over|above|beyond)\s+(?=\d[\d.,\s]{0,12}(?:t|kgs?|tonnes?|tons?|MT)(?![A-Za-z]))|(?:(?<=\d\s[tT])|(?<=\d[tT])|"
            r"(?<=[kK][gG])|(?<=tonnes)|(?<=\stons)|(?<=\d\sMT))\s+(?:and|or)\s+(?:above|over|more|heavier)(?![A-Za-z])|"
            r"[>＞]\s*(?=\d)|[吨斤克](?:及|或)?以上")
# Every frame that carries panels is one kind of thing, whatever the tender calls it: 周转架, 运输架, 专用钢制运输架, 插放架; "steel transport
# frames", "each frame". A scaffold (脚手架), a bracket (支架) and a truss (桁架) carry none, nor does the frame of a window
_CN_CARRIER = (r"(?:专用|(?![每个只件套座单一各该此在于用以由将与和及或连同含加的把为是其至到任入所有部得过应须需空按])[一-鿿]){0,6}?"
               r"(?<!脚手)(?<!操作)(?<!支撑)(?<![支框构桁骨屋网刚排塔井搭满堂外爬吊上下书装])架(?:子|体)?(?!设(?!计)|空|构|桥|立筋|线|梁)")
_NO_CARRIER = r"(?=frame)" + "".join(f"(?<!{word} )" for word in "window door panel unit aluminium aluminum sub main structural space portal building concrete "
                      "glass glazing wall spandrel vent opening scaffold access time picture inner outer its the".split()) + r"(?<!sub-)"
_OF_A_WINDOW = r"(?!\s+of\s+(?:(?:the|an?|each|any|all)\s+)?(?:\w+\s+)?(?:windows?|doors?|panels?|units?|buildings?|glass|openings?|canop(?:y|ies)))"
_EN_CARRIER = (r"(?:(?:(?:steel|metal|transport(?:ation)?|transit|shipping|delivery|packing|storage|returnable|reusable|loaded|laden|galvani[sz]ed|"
               r"purpose[\s-](?:made|built))\s+){1,4}frames?|"
               r"(?=frame)(?:(?<=each\s)|(?<=every\s)|(?<=any\s)|(?<=per\s)|(?<=no\s)|(?<=single\s)|(?<=one\s)|(?<=\sa\s)|(?<=such\s)|(?<=/)|(?<=/\s))frame|"
               r"frames?(?=,?\s+(?:(?:when|if|once|is|are|being)\s+)?(?:fully\s+)?(?:loaded|laden|packed|carrying|holding)(?![A-Za-z]))|" + _NO_CARRIER
               + r"frames)" + _OF_A_WINDOW)
_EN_BOX = r"(?:timber|wooden|wood|plywood|packing|steel)\s+(?:cases?|box(?:es)?)"
# the subject of a mass limit: a container (its gross mass is checked against the plan), a package or a lift (a
# stillage, a crate, a crane's safe working load - never a container limit) or a vehicle (a truck's GVW includes the truck)
_SUBJECT_WORDS = {
    # what a container, a stillage or a crane has, hangs from or stands on: its rating is no limit on the thing itself
    "other": r"(?:lashing|securing|anchor(?:age|ing)?|lifting|tie[\s-]?down)\s+(?:points?|rings?|eyes?|lugs?|bars?|rails?|rods?|belts?|straps?|chains?|ropes?|gear)|"
             r"lashings?|d-rings?|rings?|(?:lifting|runway|monorail)\s+beams?|spreaders?(?:\s+(?:bars?|beams?|frames?))?|slings?|shackles?|straps?|lugs?|"
             r"twist[\s-]?locks?|corner\s+(?:castings?|fittings?)|axles?|floors?|slabs?|decks?|platforms?|绑扎点|系固点|地环|吊点|吊耳|吊环|吊梁|吊索|吊带|吊具|"
             r"扁担梁|卸扣|钢丝绳|绑带|角件|车轴|单轴|轴(?=荷|重|载)|地面|楼面|楼板|平台|堆场",
    "container": r"containers?|CTUs?|(?:20|40|45)\s*(?:ft|foot|feet|['’])?\s*-?\s*(?:HQ|HC|GP|DV|DC)|集装箱|货柜|柜",
    "package": r"stillages?|a[-‐–\s]frames?(?!\s+of(?![A-Za-z]))|crates?|" + _EN_BOX + r"|packages?|pallets?|bundles?|(?<!flat )(?<!flat-)racks?|skids?|cages?|"
               r"cassettes?|trolleys?|doll(?:y|ies)|"
               + _EN_CARRIER + r"|loads?\s+(?:to\s+be\s+|being\s+)?(?:lifted|hoisted)|(?:lifted|hoisted)\s+loads?|panels?|pieces?|"
               r"items?|units?|lifts?|lifting|cranes?|hoists?|SWL|forklifts?(?:\s+trucks?)?|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|[每单整]架|" + _CN_CARRIER
               + r"|[每单]件(?:包装|货物)|包装件|包装箱|木箱|铁箱|板条箱|托盘|每托|单托|单件|每件|构件|"
               r"板块|塔吊|起重|吊",
    "vehicle": r"trucks?|lorr(?:y|ies)|vehicles?|trailers?|prime\s+movers?|tractor(?:s|\s+units?)?|chassis|GVW|车辆|货车|卡车|挂车|拖车|牵引车|车头|车货|整车|每车|单车(?=载|重|总|装|不|限|最)",
}
_SUBJECT_RE = re.compile("|".join(f"(?P<{name}>(?<![A-Za-z])(?:{words})(?![A-Za-z]))" for name, words in _SUBJECT_WORDS.items()), re.I)
_ANY_SUBJECT = "|".join(f"(?:{words})" for words in _SUBJECT_WORDS.values())
# how a limit names its subject, most specific first: "the gross mass of each loaded container", "per stillage",
# "each delivery truck", "container weight"
_SUBJECT_FRAMES = (
    re.compile(r"(?:mass|weight|wt\.?|payload|VGM|load|limit|tonnage)\s+(?:of|per|for|in)\s+(?:(?:each|every|any|a|an|the|one|single|"
               r"individual|loaded|laden|packed|such)\s+){0,3}(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")(?![A-Za-z])", re.I),
    re.compile(r"(?<![A-Za-z])(?:per|each|every|any|single|individual|no)\s+(?:[\w'’-]+\s+){0,2}?(?:" + _ANY_SUBJECT
               + r")(?![A-Za-z])|(?:每一?|单|各)(?:个|只|件|套|台|座)?(?:" + _ANY_SUBJECT + r")", re.I),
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
_INCLUDED = r"(?<![A-Za-z])(?:including|incl\.?|inclusive\s+of|together\s+with)\s+[^,;:()]{0,80}"
_INCLUDED_RE = re.compile(_INCLUDED + r"|[（(](?:包括|包含|含)[^（）()。；;]{0,60}", re.I)
_INCLUDED_APPOSITIVE_RE = re.compile(r",\s*" + _INCLUDED + r"\s*,", re.I)
# "... shall weigh no more than 1,500 kg each": a bare "each" after the figure
# where one part of a sentence ends and the next begins, for a trailing "each"; and a list of subjects, which is none
_CONJUNCT_RE = re.compile(r"[,;:]|(?<![A-Za-z])(?:and|but|while|whereas)(?![A-Za-z])", re.I)
_SUBJECT_LIST_RE = re.compile(r"(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")(?:\s*(?:,|/|&|\band/or\b|\bor\b|\band\b|、|或者?|和|及|与)\s*"
                              r"(?:(?:the|all|any|each|every|loaded|laden)\s+)?(?:" + _ANY_SUBJECT + r")(?![A-Za-z]))+", re.I)
_TRAILING_EACH_RE = re.compile(r"\s*(?:each|apiece|per\s+piece)(?![A-Za-z])", re.I)
# The holder counts, not the noun next to the figure: "a stillage loaded with panels", "每个A字架连同板块" limit the stillage.
# A panel, a piece or a unit holds nothing: behind a holder it is what the holder holds, joined to it by one of these words
_PIECE_RE = re.compile(r"(?i)(?:panels?|pieces?|items?|units?|板块|构件|单件|每件)")
_HOLDS_RE = re.compile(r"[+＋&]|(?<![A-Za-z])(?:with|of|for|contain\w*|hold\w*|carr(?:y|ies|ying)|transporting|hauling|accommodat\w+|includ\w+|incl|"
                       r"compris\w+|plus|together|"
                       r"(?:and|or)\s+(?:its|their|all|the)|" + "|".join(_FEW) + r")(?![A-Za-z])|\d|连|及|含|包括|装|内|上|放|存|承载|的|和|与|加|所", re.I)
# "in each container", "of the container": the noun is a place or a part of something, not what is weighed
# "板块连同运输架", "panels together with their stillage": both are weighed, and the holder is what holds
_WITH_LINK_RE = re.compile(r"\s*(?:[+＋&]|(?:together\s+)?with(?:\s+(?:its|their|the|all))?|plus|including(?:\s+the)?|and\s+(?:its|their)|连同?|含|及其|加)\s*", re.I)
_JOINED_LINK_RE = re.compile(r"\s*(?:连同?|及其?|和|与|加|[+＋&]|(?:together\s+)?with|plus|and|including|incl\.?)\s*(?:(?:its|their|the|a)\s+)?", re.I)
_PLACE_LINK_RE = re.compile(r"\s*(?:['’]s\s+|(?:of|in|on|at|inside|within|for|to|from|under)\s+(?:(?:the|a|an|each|every|any|all|one|loaded|laden|"
                            r"shipping)\s+){0,3})", re.I)
_HELD_LINK_RE = re.compile(r"\s*(?:(?:loaded|packed|placed|carried|stowed|shipped|stored)\s+)?(?:in|on|per|of|within|inside|into|onto)\s+(?:[\w'’-]+\s+){0,3}", re.I)
# what stands between a noun and the figure when the figure is said of that noun alone: "crates of not more than 2 t", "a crane rated 50 t",
# "containers whose gross mass shall not exceed 20 t" - and no verb of the sentence's own
_FINITE_RE = re.compile(r"[;；，。]|,\s|(?<![A-Za-z])(?:shall|must|should|may|can|cannot|will|is|are|was|were|be|has|have|had|need|and|but)(?![A-Za-z])", re.I)
_RELATIVE_RE = re.compile(r"\s*(?:,\s*)?(?:that|which|whose|who)(?![A-Za-z])", re.I)
# how far before a figure the reader looks for what it limits: a frame is a few words, and a bounded look keeps a
# 130 kB clause with hundreds of figures linear (it was quadratic: every figure re-scanned the sentence before it)
_LOOK_BACK = 240
# what a loaded shipping container's limit can be, in kg (an empty 20GP is ~2,200 kg; no ISO container is rated
# above ~36 t): a container figure outside this range is a misreading, and goes to a person
_CONTAINER_KG = (1000.0, 40000.0)
# "20 t per container", "2,000 kg each crate", "1.5 t/stillage", "10 t of panels per container": the subject named right after the figure
_WORD = r"(?:(?!(?:in|on|of|for|at|by|to|with|and|or|from|per|when|if|as|during|within|shall|must|is|are)(?![A-Za-z]))[\w'’./-]+\s+)"
_EACH_BEFORE_RE = re.compile(r"(?:(?<![A-Za-z])(?:each|every|any|no|per|single|individual|(?P<weak>an?|one))\s+" + _WORD + r"{0,3}|(?:每一?|单|各|"
                             r"任[一何])(?:个|只|件|套|台|辆|块|片|座|组)?\s*)$", re.I)
_AFTER_FIGURE_RE = re.compile(r"\s*(?:(?:gross|net|max(?:imum|\.)?|payload)\s+)?(?:(?:(?:per|each|every|an?|(?:in|on)\s+(?:each|every|any))\s+|/\s*|每(?:个|只|件|台|辆)?\s*)|"
                             r"of\s+" + _WORD + r"{1,4}?(?:(?:loaded|packed|placed|carried|shipped)\s+)?(?:(?:in|into|on|onto|for|to)\s+)?(?:per|each|"
                             r"every|any|an?)\s+)"
                             + _WORD + r"{0,3}?(?P<holder>" + _ANY_SUBJECT + r")(?![A-Za-z])", re.I)
# "24 t for containers and 2 t for stillages", "a 30 t road limit for vehicles" - where nothing before the figure names a holder ("the
# crane is rated 24 t for containers")
_FOR_HOLDER_RE = re.compile(r"\s*(?:(?:[A-Za-z]+\s+){0,2}(?:limit|restriction)\s+|(?:gross|net|max(?:imum|\.)?)\s+)?for\s+(?:(?:all|any|each|every|"
                            r"the|an?|one|loaded|laden|single)\s+){0,3}(?P<holder>" + _ANY_SUBJECT
                            + r")(?![A-Za-z])(?!\s+(?:handling|lifting|loading|unloading|transport|operations?)(?![A-Za-z]))", re.I)
# "the 26 t container limit", "a 2 t stillage weight limit"
_LIMIT_OF_RE = re.compile(r"\s*(?:(?:gross|net)\s+)?(?P<holder>" + _ANY_SUBJECT + r")\s+(?:(?:gross|weight|mass|load|lifting)\s+){0,2}(?:limit|"
                          r"restriction|capacity)(?![A-Za-z])", re.I)
# "10 t of panels", "10吨板块": the figure is the mass of what is loaded
_OF_CARGO_RE = re.compile(r"\s*(?:of\s+" + _WORD + r"{0,3}?(?:panels?|units?|pieces?|glass|glazing|cargo|goods|materials?|products?)(?![A-Za-z])|"
                          r"的?(?:板块|货物|构件|玻璃|材料))", re.I)
# a figure per square metre or per metre run is a pressure or a line load, per cubic metre a density: never the mass of a thing.
# "per day", "per lashing": the figure is per something the reader does not know - a person reads whose limit it is
_MEASURE = (r"(?:(?:(?:square|sq\.?|cubic|cu\.?|linear|lineal|lin\.?|running|run)\s*)?(?:met(?:re|er)s?|m|ft|foot|feet|"
            r"yards?)(?:\s*\^?\s*[23²³](?!\d))?(?![A-Za-z])|"
            r"sqm|sqft|[lr]m(?![A-Za-z])|㎡|平方米?|平米|立方米?|延长?米|米)")
_PER_MEASURE_RE = re.compile(r"\s*(?:gross\s+)?(?:/|(?:per|each|every)\s|每)\s*" + _MEASURE, re.I)
_MEASURE_BEFORE_RE = re.compile(r"(?:(?<![A-Za-z])(?:per|each|every|any)\s+(?:one\s+|1\s*)?|/\s*|每一?)" + _MEASURE, re.I)
_PER_OTHER_RE = re.compile(r"\s*(?:(?:gross|net)\s+)?(?:/\s*|per\s+|an?\s+(?=(?:day|week|month|year|trip|shift|floor)(?![A-Za-z]))|每)(?=[A-Za-z一-鿿])", re.I)
# what a figure may be besides the limit of a thing: a tolerance, a test load, a share of another figure ("90 % of 26 t"), a price
_OTHER_FIGURE_RE = re.compile(
    r"(?<![A-Za-z])(?:differences?|deviat\w+|toleranc\w+|variations?|discrepanc\w+|accura\w+|test(?:ed|ing|s)?|proof|trial|per\s?cent|surcharges?|charge[sd]?|fees?|"
    r"penalt\w+)(?![A-Za-z])|\d\s*[%％]|(?<![\d.])\d(?:\.\d+)?\s*(?:x|×|times)\s+(?=[A-Za-z])|(?:S|US)?\$|误差|偏差|差异|公差|允差|精度|试验|测试|试吊|百分之|倍|\d\s*元|费|罚", re.I)
_DEVIATION_RE = re.compile(r"(?i)(?<![A-Za-z])(?:differences?|deviat\w+|discrepanc\w+|variations?)(?![A-Za-z])|误差|偏差|差异|(?:重量|质量|之|相)差|差[值额]")
_SHARE_AFTER_RE = re.compile(r"\s*的?\s*(?:\d+(?:\.\d+)?\s*[%％]|百分之)")
# ... or the mass of a whole floor or shipment, or of several things together
_TOGETHER_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:each|every|any|per|one|a|an|single|whole|entire)\s+(?:floor|storey|level|shipment|delivery|consignment|batch|lot|trip|zone|day|week)|"
    r"(?:(?:combined|aggregate)\s+(?:[\w-]+\s+){0,2}of\s+(?:the\s+)?all|"
    r"(?:combined|total|aggregate|overall|gross)\s+(?:[\w-]+\s+){0,2}of\s+(?:the\s+)?(?:both|" + "|".join(_FEW[1:]) + r"|[2-9]|\d\d))\s+(?:the\s+)?(?:[\w-]+\s+){0,2}?"
    r"(?:containers|trucks|lorries|vehicles|trailers|stillages|crates|pallets|racks|a-frames|packages|bundles)|"
    r"(?:" + "|".join(_FEW[1:]) + r"|both)\s+(?:[\w-]+\s+){0,2}?(?:containers|trucks|lorries|vehicles|trailers|stillages|crates|pallets|racks|"
    r"a-frames|packages|panels|units))(?![A-Za-z])|"
    r"每一?(?:楼层|层|批|次(?![吊起])|日|天|趟|周|月|区)|(?:整|本|同|单)(?:批|层)|[两二三四五六七八九十]\s*(?:个|只|件|台|辆|块|套)[^，,。；;\d]{0,10}?(?:总重|合计|共)", re.I)
# "包装箱可以两层堆放，上层重量不得超过1吨": what may stand on top is no limit of every crate
_ON_TOP_RE = re.compile(r"(?<![A-Za-z])(?:(?:upper|top)\s+(?:layer|tier|crate|stillage|pallet|one)|(?:stacked|placed|loaded)\s+on\s+top)(?![A-Za-z])|[上顶]层", re.I)
# "containers of up to 10 t may be delivered to Gate 2", "20吨以下的集装箱每柜150元": a class of things, and no limit
_CLASS_AFTER_RE = re.compile(r"\s*(?:(?:gross|net|each|or\s+less|(?:and|or)\s+(?:below|under))\s+)*(?P<modal>may|can|shall|must|should|will|need)\s+"
                             r"(?:(?:only|also)\s+)?(?:be\s+)?(?!(?:(?:only|also|be)\s|not|us|accept|allow|permit|admit|provid|suppl|employ|enter|"
                             r"pass|ship|transport|pack|reject|refus|return|turn|sen[dt]|ban|prohibit|forbid|den))[a-z]", re.I)
_CLASS_CN_RE = re.compile(r"\s*(?:及|或)?以[上下内]的")
# "pallets and crates: maximum 1,000 kg and 2,000 kg respectively": which figure is whose is not taken apart
_RESPECTIVELY_RE = re.compile(r"(?i)(?<![A-Za-z])respectively(?![A-Za-z])|分别")
# whether a limit counts the empty container: "excluding tare", "container tare not included", "before tare", "net of the empty
# container", "不包括柜体自重" are limits on the cargo. A tare word beside a "not" the reader does not know leaves it open
_TARE_WORD = (r"(?:tare(?:\s+(?:weight|mass))?(?:\s+of\s+the\s+(?:empty\s+)?container)?|(?:(?:own|empty|unladen|dead)\s+)?(?:weight|"
              r"mass)\s+of\s+(?:the\s+)?(?:empty\s+)?(?:container|box)(?:\s+itself)?|"
              r"(?:empty\s+(?:container|box)|(?:container|box)\s+itself|container(?:['’]s)?\s+(?:own\s+)?(?:weight|mass|tare)|(?:container|"
              r"box)(?=\s*(?:[,.;)）]|$))))")
_TARE_CN = r"(?:(?:集装箱|货柜|柜体|箱体|空柜|空箱|柜子?|箱子?)(?![内里板架门装])(?:本身|自身)?的?(?:自重|皮重|重量|重)?|自重|皮重)"
_EXCL_TARE_RE = re.compile(
    r"(?:excluding|excl\.?|exclusive\s+of|not\s+(?:including|counting)|net\s+of|without|before|less|minus)\s+(?:the\s+|any\s+)?(?:container(?:['’]s)?\s+|box\s+)?"
    + _TARE_WORD + r"(?![A-Za-z])|"
    + _TARE_WORD + r"\s+(?:(?:is|are|being|shall\s+be)\s+)?(?:not\s+(?:included|counted|considered)|excluded|extra|additional|on\s+top|to\s+be\s+added)(?![A-Za-z])|"
    r"(?:不(?:得|应|需)?(?:含|包括|包含|计入|计算|计|算入?)|未(?:含|包括|包含|计入|计)|除去|除掉|扣除|扣减|减去)" + _TARE_CN + r"|"
    r"(?:集装箱|货柜|柜体|箱体|空柜|空箱|柜|箱)?(?:本身|自身)?的?(?:自重|皮重|柜重|箱重)(?:不(?:计|含|算|包括|包含)|未(?:计|含)|除外|另计|另算|另加)|不含柜", re.I)
# "24 t plus tare": beside the figure the tare comes on top ("the cargo plus tare shall not exceed 24 t" counts it)
_PLUS_TARE_RE = re.compile(r"\s*(?:gross\s*|net\s*)?[,，(（]?\s*(?:(?:plus|in\s+addition\s+to|on\s+top\s+of)\s+(?:the\s+)?" + _TARE_WORD
                           + r"|(?:另加|外加|再加)" + _TARE_CN + r")", re.I)
_TARE_RE = re.compile(r"tare|including\s+the\s+container|incl\.?\s+(?:the\s+)?container|all[\s-]in|box\s+included|含柜|柜重(?!量)|箱体自重|柜体自重|柜自重|(?:集装箱|货柜)的?自重|含箱|皮重", re.I)
_TARE_PART_RE = re.compile(r"(?<![A-Za-z])tare(?![A-Za-z])|empty\s+(?:container|box)|container\s+itself|(?:own|dead)\s+(?:weight|mass)|自重|皮重|柜重(?!量)|箱重|空柜|空箱", re.I)
_LEFT_OUT_RE = re.compile(r"(?<![A-Za-z])(?:exclu\w+|excl|before|net\s+of|less|minus|besides|apart|ignor\w+|disregard\w*|deduct\w*|subtract\w*|"
                          r"separate\w*|extra|additional\w*|on\s+top)(?![A-Za-z])|不|未|无|非|除|另|扣|减", re.I)
_CARGO_WORDS = r"(?:cargo|goods|freight|contents)"
_CARGO_BASIS_RE = re.compile(
    r"payload|cargo\s+(?:mass|weight)|net\s+(?:mass|weight)|(?<=[tgsTS]\s)net(?![A-Za-z])|"
    r"(?:mass|weight|load|tonnage)\s+of\s+(?:(?:the|all|any)\s+)?" + _CARGO_WORDS + r"(?!\s+containers?)|"
    + _CARGO_WORDS + r"\s+(?:(?:loaded|packed|carried|stowed|stuffed|placed)\s+)?(?:per|(?:in|into|inside|within|of)\s+"
    r"(?:any|each|every|one|an?|the|single))\s+(?:[\w'’-]+\s+){0,3}?(?:containers?|CTUs?|(?:20|40|45)\s*(?:HQ|HC|GP))|"
    + _CARGO_WORDS + r"\s+(?:only(?![A-Za-z])|(?:shall|must|may|is|to)\s+not\s+(?:exceed|weigh|be\s+(?:more|heavier)))|"
    r"货重|货载|净重|货物(?:总|的)?(?:重|不)|(?:柜内|箱内|所装|内装|装载)(?:的)?货物|装货(?:重|量|不)", re.I)
_GROSS_WORD_RE = re.compile(r"gross|(?<![A-Za-z])(?:VGM|MGW)(?![A-Za-z])|毛重", re.I)
# the "not" of a limit is understood ("shall not exceed", "must never be loaded above", "no later than"): it refuses nothing
_LIMIT_NOT_RE = re.compile(r"(?<![A-Za-z])(?:not|no(?:\s+(?:case|event|circumstances|time|account))?|never|cannot|nor|none\s+(?:may|shall|must|should|"
                           r"is|are))\s+(?:to\s+)?(?:(?:be|weigh|carry|have|hold|bear|load(?:ed)?|fill(?:ed)?|pack(?:ed)?)\s+){0,2}"
                           r"(?:exceed(?:ing|ed)?|(?:more|heavier|greater|longer|wider|higher|taller|later|earlier)\s+than|in\s+excess\s+of|(?:over|"
                           r"above|beyond)(?=\s+\d))(?![A-Za-z])"
                           r"|(?:不(?:得|应|能|宜|可|许|准)?|严禁|禁止|切勿|请勿)(?:超过|超出|大于|高于|多于|重于|长于|宽于|晚于|迟于|超(?=\s*[\d一二两三四五六七八九十]))", re.I)
_LOWER_BOUND_RE = re.compile(r"\b(?:min(?:imum)?|at\s+least|(?:not|no|never)\s+(?:be\s+|fall\s+|drop\s+|weigh\s+)?(?:less\s+than|lighter\s+than|"
                             r"(?:below|under)(?=\s+\d)))\b|"
                             r">=|≥|至少|最低|最少|下限|不(?:得|应|能|宜)?(?:小于|低于|少于)", re.I)
_POSITIVE_COMPARISON_RE = re.compile(r"\b(?:exceed(?:s|ed|ing)?|(?:more|heavier|greater)\s+than|in\s+excess\s+of)\b|" + _OVER_KG
                                     + r"|超过|超出|超(?=\s*\d)|大于|高于|多于|重于", re.I)
_REJECT_OVER_RE = re.compile(
    r"\b(?:not|never|cannot)\s+(?:be\s+)?(?:accepted|allowed|permitted|admitted|received|enter|use|pass|drive|cross|access|proceed|travel)\b|"
    r"\b(?:prohibited|forbidden|banned|barred|rejected|refused|unacceptable)\b|\bturned\s+away\b|\bno\s+(?:entry|access|admission)\b|"
    r"(?:不得|禁止|严禁|不准|不允许|不能|不可|谢绝)(?:进场|入场|进入|驶入|通行|通过|上路|入内|使用)|禁行|禁入|拒收|不予(?:接收|放行|收货)", re.I)
_NO_SUBJECT_UPPER_RE = re.compile(
    r"\bno\s+(?:[\w'-]+\s+){0,4}(?:" + _ANY_SUBJECT + r")(?![A-Za-z])"
    r"(?:(?!\b(?:and|while|but)\b)[^.;,:\d]){0,100}?"
    r"(?:(?:exceed(?:s|ed|ing)?|(?:more|heavier|greater)\s+than)\b|(?:over|above|beyond)(?=\s+\d))", re.I)
# what a limit leaves out is no refusal ("not including dunnage")
_LEAVES_OUT_RE = re.compile(r"(?<![A-Za-z])(?:not\s+(?:including|counting)|without\s+(?=dunnage|packaging|lashing))", re.I)
_NEG_RE = re.compile(r"(?<![A-Za-z])(?:not|no(?!\.)|never|cannot|neither|nor|none|nothing|without|avoid\w*)(?![A-Za-z])|n['’]t(?![A-Za-z])|"
                     r"不(?=得|应|宜|可|能|准|许|允|要|予|接受|适|足|到|是|再|受)|无(?:需|须|法)|勿|禁止|严禁|避免", re.I)
# words that lift a rule or bind it to a condition: "may be raised to 26 t only in writing", "need not be upright", "unless separated by
# battens". Such a sentence says something else than its plain words: no number and no label is taken from it
_LIFT_RE = re.compile(
    r"(?<![A-Za-z])(?:unless|except(?:ing|ions?|ional|ionally)?|exempt\w*|waive\w*|relax\w*|other\s+than|apart\s+from|aside\s+from|save\s+(?:for|that|where|with)|"
    r"need(?:s|ed)?\s+not|no\s+(?:need|requirement|obligation|circumstances)|not\s+(?:be\s+|strictly\s+|always\s+|normally\s+)?(?:required|necessary|"
    r"needed|mandatory|compulsory|obligatory|essential|applicable|apply)|"
    r"unnecessary|optional(?:ly)?|(?:raised|increased|extended|lifted)\s+(?:up\s+)?(?:to|by)|may\s+be\s+(?:raised|increased|exceeded|extended)|"
    r"(?:with|upon|subject\s+to|after|by|on|under)\s+(?:(?:the|a|an|any|prior|written|express|special|specific|separate|formal)\s+){0,4}"
    r"(?:approval|consent|permission|permits?|agreement|authori[sz]ation|dispensation|arrangement|request)|"
    r"in\s+writing|written\s+(?:approval|consent|permission|agreement)|if\s+(?:so\s+)?(?:approved|agreed|permitted|authori[sz]ed))(?![A-Za-z])|needn['’]t|"
    r"除非|除外|例外|除[^，,。；;]{1,20}?以?外|特殊情况|特批|经[^。；;，,]{0,20}?(?:批准|同意|许可|认可)|书面(?:同意|批准|许可)|放宽|豁免|不适用|无需|无须|不必|不需|不用|免于|原则上|"
    r"可(?:以)?(?:超过|超出|提高|增加|调整|适当)|(?:提高|增加|增大)(?:至|到)", re.I)
# ... but the rule itself stands in "shall not exceed 24 t unless otherwise agreed" and "without the prior written approval of the Main
# Contractor"; and a mass "declared in writing" binds no limit to a letter
_SURE_LIFT_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:(?:unless|except\s+(?:as|where)|save\s+(?:as|where))\s+(?:(?:otherwise|specifically|expressly|previously)\s+){0,2}"
    r"(?:agreed|approved|permitted|authori[sz]ed|allowed|stated|specified|noted|directed|instructed|indicated|shown)|"
    r"unless\s+(?:the\s+)?(?:[\w'’-]+\s+){1,4}?(?:agrees?|approves?|permits?|consents?|directs?|instructs?|allows?)|"
    r"(?:without|except\s+with|save\s+with)\s+(?:(?:the|a|an|any|prior|written|express|specific)\s+){0,5}(?:approval|consent|permission|permit|"
    r"agreement|authori[sz]ation))(?![A-Za-z])"
    r"(?:\s+otherwise)?(?:\s+in\s+writing)?(?:\s+(?:by|of|from)\s+(?:the\s+)?[\w'’-]+(?:\s+(?-i:[A-Z])[\w'’-]*){0,3})?(?:\s+in\s+(?:writing|advance))?|"
    r"(?:declar|notif|submit|confirm|record|giv|stat|report|advis|inform|provid)\w*\s+(?:[\w'’-]+\s+){0,6}?in\s+writing)|"
    r"除非?[^，,。；;]{0,8}?另[^，,。；;]{0,8}?(?:外|规定|约定|说明|要求|同意|指示)|未经[^，,。；;]{0,24}?(?:批准|同意|许可|认可)", re.I)
_SENTENCE_RE = re.compile(r"(?<=[;。；])\s*|(?<![Mm]ax)(?<!No)(?<!Nos)(?<!Cl)(?<!incl)(?<!excl)(?<!approx)(?<!Art)"
                          r"(?<=[a-z0-9)\]%])\.\s+(?=[A-Z(])")
_SEQUENCE_RE = re.compile(r"sequenc|installation\s+programme|installation\s+program|delivery\s+schedule|just[\s-]in[\s-]time|"
                          r"call(?:ed)?[\s-]off|order\s+of\s+(?:erection|installation)|level\s+by\s+level|floor\s+by\s+floor|"
                          r"按.{0,8}(?:顺序|进度)|(?:到货|进场|交货|发货)的?(?:顺序|次序)|安装(?:进度|顺序|次序)|分批|交货计划|到货计划|"
                          r"按(?:楼层|层)[^。；;，,]{0,10}?(?:到货|交货|送货|进场|发货)|逐层(?:到货|交货|送货|进场|发货)", re.I)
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
    + r"(?!\d|:\d)(?:\s*,?\s*\(?(?:(?:on|from|every)\s+)?(?:(?:all|any|normal)\s+)?" + _DAYS + r")?|"
    + _CN_DAY + r"?\s*(?:的)?\s*" + _CN_CLOCK + r"\s*(?:至|到|-|–|—|~|～)\s*(?:次日|翌日|第二天|当日)?\s*" + _CN_CLOCK, re.I)
_NO_DELIVERY_RE = re.compile(r"no\s+deliver(?:y|ies)\b(?:\s+(?:is|are|shall\s+be|will\s+be))?(?:\s+(?:allowed|permitted|accepted|made))?\s+"
                             r"(?:on|during)\s+(?:any\s+)?" + _DAYS + r"|"
                             r"(?:(?:周|星期)[一二三四五六日天]|周末|(?:法定)?节假日|公众假期|公共假期|假日|春节)[^。；;，,\d]{0,24}?(?:不得|禁止|严禁|不准|不接受|不安排|不允许)[^。；;，,]{0,4}?"
                             r"(?:送货|进场|进入工地|入场|卸货|到货|收货|运输)", re.I)
_HOURS_PART_RE = re.compile(r"[,，、；;]|(?<![A-Za-z])(?:but|however|while|whereas)(?![A-Za-z])|但是?|\s+and\s+(?=(?:no|not|only)\s)", re.I)
# ... and with one hour only: "no deliveries before 9 am or after 5 pm", "17:00以后不得送货"
_NO_DELIVERY_AT_RE = re.compile(
    r"(?<![A-Za-z])no\s+(?:[\w'’-]+\s+){0,3}?(?:deliver(?:y|ies)|vehicles?|lorr(?:y|ies)|trucks?)(?![A-Za-z])[^.;]{0,50}?(?:before|after|until|"
    r"earlier\s+than|later\s+than)\s+" + _CLOCK
    + r"(?:\s*,?\s*(?:or|and|nor)\s+(?:before|after|until)\s+" + _CLOCK + r")?|"
    + _CN_CLOCK + r"\s*(?:以|之)?[前后][^。；;，,]{0,8}?(?:不得|禁止|严禁|不准|不接受|不允许)[^。；;，,]{0,8}?(?:送货|进场|进入|驶入|卸货|到货|通行|入场)", re.I)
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
                              r"traffic|time|送货|进场|时间|进入|驶入|通行|限行|禁行|工地|卸货|到货|收货|接收|货车|车辆", re.I)
# hours in which nobody delivers: "no deliveries between ...", "shall not enter the site between ...", "不得送货", "避开"
_SHUT_RE = re.compile(r"(?<![A-Za-z])(?:(?:no|not|never|cannot)[\s-]+(?:(?:be|to|any|normally|generally|heavy|large|goods|panel|material|construction|"
                      r"further|such|site|container|delivery)\s+){0,3}"
                      r"(?:deliver\w*|vehicles?|lorr(?:y|ies)|trucks?|trailers?|containers?|access|entry|traffic|movements?|unload\w*|made|allow\w*|"
                      r"permit\w*|accept\w*|receiv\w*|admit\w*|enter\w*|arriv\w*|"
                      r"take\s+place|carried\s+out|schedul\w*|use[ds]?|call)|prohibit\w*|forbidden|forbid\w*|banned|barred|refused|rejected|"
                      r"disallowed|unacceptable|avoid(?:ed|ing|s)?)(?![A-Za-z])|"
                      r"(?:不得|不准|不允许|不许|不可|不能|不应|不接受|不予|不安排|禁止|严禁|谢绝)[^，,。；;、]{0,8}?(?:送|进|入|行|卸|到|运|收|停|交货)|不接收|不收|禁行|禁运|禁入|避开|避免|错开", re.I)
# hours in which somebody does: "are allowed", "will be received", "are limited to", "shall enter". Any other verb ("will be turned
# away", "are charged double") says something the program does not know, and the sentence stands there itself
_BE_OR_MODAL_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|should|will|may|can|is|are|be)(?![A-Za-z])", re.I)
_OPEN_RE = re.compile(
    _BE_OR_MODAL_RE.pattern + r"\s*(?:(?:be|only|normally|generally|usually|also|strictly|to)\s+){0,3}(?:"
    r"(?:(?:at|on|in|during|as|from|between|the|follows|periods?|hours|times?|of|working|normal|site|to|and|or|" + _DAY + r"),?\s*){0,16}(?:$|[(,.;:–—-])|"
    r"(?:allow\w*|permit\w*|accept\w*|receiv\w*|admit\w*|made|schedul\w*|arrang\w*|carried\s+out|(?:limited|restricted|confined)\s+to|open|available|possible|"
    r"enter|arrive|deliver(?:ed)?|take\s+place|unload(?:ed)?|come|only)(?![A-Za-z]))|[一-鿿]", re.I)
# a Chinese sentence gives delivery hours when it says nothing beside them: "分包商应在送货前一天9:00至10:00电话确认" does not
_CN_HOURS_WORDS_RE = re.compile(
    r"送货|送达|送[至到]|运[抵达至]|高峰|进场|到场|入场|到货|交货|卸货|卸车|收货|接收|运输|通行|进入|驶入|进出|出入|施工|作业|工作|营业|开放|安排|允许|准许|许可|方可|只能|只准|仅限|限于|必须|应当|使用|完成|进行|到达|抵达|"
    r"之间|之内|期间|范围|时间|时段|每日|每天|每周|工作日|节假日|公众假期|周末|(?:周|星期)[一二三四五六日天]|夜间|晚间|白天|日间|早上|上午|下午|晚上|次日|货车|卡车|车辆|集装箱|货柜|拖车|车|所有|全部|材料|货物|板块|幕墙|单元|"
    r"构件|工地|现场|场地|项目|工程|大门|门口|入口|平台|堆场|供应商|分包商|承包商|总包|一般|通常|正常|规定|具体|如下|[可只仅限应须需宜在于为是的内时段至到各方和及与并且以由对向该本此其请均都也才能得区分每或]")
# ... and words after which the hours may mean either
_EITHER_HOURS_RE = re.compile(r"(?<![A-Za-z])(?:outside|first|last|latest|earliest|(?:permits?|escorts?|approval)\s+(?:(?:is|are|will\s+be|"
                              r"shall\s+be)\s+)?(?:required|needed)|"
                              r"exclud\w+|save(?=\s+(?:between|from|during|on))|lunch|breaks?|restrict\w*(?!\s+to(?![A-Za-z]))|clos(?:ed|es|ure)|shut|"
                              r"suspend\w*|ceas\w+|stop(?:s|ped)?|"
                              r"(?:with|without|by|need|requir\w+|obtain)\s+(?:an?\s+)?(?:permits?|escort|approval))(?![A-Za-z])|"
                              r"以外|之外|(?<=[\d点时分半])\s*外|限行|关闭|封闭|停止|暂停|午休|休息|非(?=\s*(?:每[日天]|[早上中下晚夜]|\d))|凭[^，,。；;]{0,8}证", re.I)
# the hours are those of deliveries only where the sentence is about them, and says so with a verb of its own or as a label before the
# times: "Deliveries: 9 am to 4 pm", "site working hours 8 am to 6 pm" - not "lunch is from 12 noon to 1 pm", "charges apply between ..."
_HOURS_ABOUT_RE = re.compile(_DELIVERY_WORD_RE.pattern + r"|(?<![A-Za-z])(?:gates?|entrance|entry|access|(?:un|off)?load(?:ing|ed)|hoists?|cranes?|"
                                                         r"receiv\w+|reception|"
                             r"(?:site|working|opening|operating|business)\s+hours)(?![A-Za-z])|大门|门口|入口|收货|接收|卸|进入|驶入|通行|送|作业时间|施工时间|工作时间", re.I)
_HOURS_LABEL_RE = re.compile(
    r"(?<![A-Za-z])(?:deliver(?:y|ies)|access|entry|hours?|times?|windows?|slots?|periods?|only|(?:limited|restricted|confined)\s+to|permitted|"
    r"allowed|accepted|open|"
    r"available|takes?\s+place)(?:\s+(?:to|on|at)\s+(?:the\s+)?site)?\s*[:(–—-]*\s*(?:(?:from|between|only|daily|to|and|or|" + _DAY + r")[\s,:(&/–-]{0,3}){0,16}$|[一-鿿]", re.I)
_HOURS_FILLER_RE = re.compile(r"(?i)(?<![A-Za-z])(?:and|or|also|again|then|on|at|in|the|from|between|every|each|daily|during|hours|of|to|" + _DAYS + r")(?![A-Za-z])")
# ... or are meant for some only: "trucks exceeding 24 t shall only enter between 11 pm and 5 am", "units over 3.5 m high shall be laid flat"
_SOME_ONLY_RE = re.compile(r"(?<![A-Za-z])(?:exceeding|(?:heavier|longer|wider|higher|taller|larger|more|greater)\s+than|(?:over|above)(?=\s+\d)|"
                           r"oversized?|abnormal|heavy\s+(?:vehicles?|goods|loads?|panels?|units?))(?![A-Za-z])|"
                           r"超过|大于|高于|以上|超限|超长|超宽|超高|超重|大件|重型", re.I)
# the height of the gate or the road, with its figure: "headroom 4.2 m at the gate", "限高 4.2 米"
_LENGTH = r"\d+(?:\.\d+)?\s*(?:(?:mm|m|met(?:re|er)s?|ft|feet)(?![A-Za-z])|米|公尺|毫米)"
_HEIGHT_RE = re.compile(
    r"(?<![A-Za-z])(?:headroom|(?:height|vertical|overhead)\s+clearance|clear(?:ance)?\s+height|height\s+(?:limit|"
    r"restriction)s?)(?![A-Za-z])[^.;,，。；\d]{0,40}?" + _LENGTH + r"|"
    r"(?<![\d.])" + _LENGTH + r"\s+(?:clear\s+)?(?:headroom|height\s+(?:clearance|limit|restriction))(?![A-Za-z])|"
    r"(?:vehicles?|lorr(?:y|ies)|trucks?|trailers?)\s+(?:(?:shall|must|to)\s+)?(?:(?:be|no|not)\s+){1,3}(?:higher|taller)\s+than\s+" + _LENGTH + r"|"
    r"(?:vehicles?|lorr(?:y|ies)|trucks?|trailers?)[^;。；]{0,120}?(?<![\d.])(?P<high>" + _LENGTH + r")\s+in\s+(?:overall\s+)?height(?![A-Za-z])|"
    r"(?:限高|限制高度|高度限制|净高|净空(?:高度)?|通行高度)[^。；;，,\d]{0,8}" + _LENGTH + r"|(?:车辆|货车|车身|整车|装载|装车)[^。；;，,\d]{0,8}高度?[^。；;，,\d]{0,8}" + _LENGTH, re.I)
# (the height of a ceiling or of a bridge over water is no gate's: these words need one of the way in; "headroom" and 限高 never did)
_WAY_IN_RE = re.compile(r"(?<![A-Za-z])(?:headroom|height\s+clearance|vehicles?|lorr(?:y|ies)|trucks?|trailers?|containers?|gates?|access|roads?|"
                        r"entrance|entry|deliver\w*|(?:un|off)?loading)(?![A-Za-z])|"
                        r"限高|车|大门|门口|入口|出入口|道路|通行|进场|工地|卸货", re.I)
# which floors go into one container: "no container shall hold panels of more than two floors", "同一柜内不得混装两个以上楼层"
_FLOOR = r"(?<![A-Za-z])(?:floors?|stor(?:ey|y|eys|ies)|levels?|zones?|elevations?)(?![A-Za-z])"
_ONE_LOAD_RE = re.compile(r"(?<![A-Za-z])(?:containers?|trucks?|lorr(?:y|ies)|trailers?|shipments?|(?:20|40|45)\s*(?:HQ|HC|GP))(?![A-Za-z])|柜|集装箱|货车|"
                          r"卡车|每车|同车|一车|分车|[每一同]批", re.I)
_FLOOR_MIX_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:mix\w*|combin\w*|separat\w*|different|same|single|one|two|three|only|per|each|\d{1,2})\s+(?:(?:the|of|any|from|for|panels?|"
    r"units?|one|two|three|single|different|than|more)\s+){0,5}" + _FLOOR
    + r"|" + _FLOOR + r"[^.;]{0,40}?(?:mix\w*|combin\w*|separat\w*|together|only|same|per)(?![A-Za-z]))|"
    r"(?:混装|分柜|分车|同一?(?:柜|车|集装箱)|[每一单]个?(?:柜|车|集装箱|批))[^。；;]{0,24}?(?:楼层|同层|[一二两三\d]\s*个?(?:以上的?|不同的?)?楼?层|按层)|"
    r"(?:楼层|同层|按层|逐层|每层|[一二两三\d]层)[^。；;]{0,24}?(?:混装|分柜|分车|同一?(?:柜|车|集装箱)|[每一单]个?(?:柜|车|集装箱))", re.I)
_HOLDS_GOODS_RE = re.compile(r"(?<![A-Za-z])(?:hold|contain(?:s|ing)?|carr(?:y|ies|ied)|load(?:ed|s)?|pack(?:ed|s)?|mix\w*|combin\w*|separat\w*|"
                             r"stuff\w*|fill\w*|stow\w*|ship(?:ped|s)?|deliver(?:ed|s)?|per\s+(?:container|truck|shipment)|put|placed|shar(?:e|ed|es|"
                             r"ing)|split)(?![A-Za-z])|"
                             r"装|混|柜|车|交货|到货|送货", re.I)
_RATIO_WORD_RE = re.compile(r"(?i)(?<![A-Za-z])(?:scales?|ratios?|slopes?|gradients?|falls?|mix(?:es)?|proportions?)(?![A-Za-z])|比例|坡度")
_CRATE_RE = re.compile(_NO_L + r"(?:crat(?:e|es|ed|ing)|" + _EN_BOX + r"|steel\s+frames?)"
                       + _NO_R + r"|包装箱|木箱|铁箱|铁架|钢架", re.I)
# what a handling clause asks for, in words a bid statement can use. The words are the clause's own: a
# clause that says "steel stillages" asks for steel stillages, not for A-frames, and a flat rack container is no rack
_UNIT_ADJECTIVE = (r"(?:purpose[\s-](?:made|built)|returnable|reusable|steel|metal|timber|wooden|galvani[sz]ed|padded|upright|vertical|"
                   r"transport(?:ation)?|delivery|glazing|glass|custom(?:[\s-]made)?|a[\s-]?frame|dedicated)")
_STILLAGE_RE = re.compile(r"(?<![A-Za-z])((?:" + _UNIT_ADJECTIVE + r"\s*,?\s+){0,4})(stillages?|a[-‐–\s]?frames?(?!\s+stillage)|(?<!flat )(?<!flat-)racks?|"
                          r"(?:(?<=transport\s)|(?<=delivery\s)|(?<=returnable\s)|(?<=reusable\s)|(?<=transportation\s))frames?|trolleys?|(?<=transport\s)cages?)"
                          r"(?![A-Za-z])", re.I)
_CN_STILLAGE = ((re.compile(r"A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架"), "A-frames"), (re.compile(r"(?<![AaＡ])(?<![AaＡ]\s)(?![架字型形])" + _CN_CARRIER), "steel frames"))
_NOT_BEFORE = (r"(?:(?<![A-Za-z])(?:not|no|never|nothing|cannot)(?![A-Za-z])(?:\s+[\w-]+){0,3}?\s+|(?<![A-Za-z])no\s+(?:[\w-]+\s+){1,6}?(?:shall|may|"
               r"must|should|will|is|are)\s+(?:to\s+)?be\s+|"
               r"(?:不得|严禁|禁止|不应|不可|不能|不允许|不准|不许|不要|切勿|请勿|勿)[^。；;，,]{0,6}?)")
_HANDLING_LABELS = (
    # (what the clause says, the label, the label when the clause forbids it)
    (r"(?<![A-Za-z])(?:upright|vertical(?:ly)?(?!\s+(?:transport|hoist|lift|access|movement)))(?![A-Za-z])|(?<![A-Za-z])on\s+(?:its\s+|their\s+)?edge(?![A-Za-z])|竖放|立放|直立|竖立|竖直|立式|垂直(?:放置|运输|装运)",
     "upright transport", "no upright transport"),
    (r"(?<![A-Za-z])(?:laid|lying|lay|lie|placed|packed|stored|shipped|delivered|transported|stacked|loaded)\s+(?:down\s+)?(?:flat(?![\s-]*racks?)|horizontal(?:ly)?|"
     r"in\s+(?:a|the)\s+"
     r"horizontal\s+position)(?![A-Za-z])|(?<![A-Za-z])flat\s+on\s+(?:timber|wooden|steel|pallets?|bearers?|battens?|skids?)(?![A-Za-z])|"
     r"平放|平躺|卧放|平置|平铺|水平(?:放置|码放|摆放|叠放|包装|装运|堆放)", "laid flat", "not laid flat"),
    (r"(?<![A-Za-z])(?:double[\s-])?stack(?:ed|ing|able|s)?(?![A-Za-z])|堆叠|叠放|堆码|叠压|(?:placed|stacked|loaded)\s+on\s+top", "stacking rules", "no stacking"),
    (r"(?:protective|peelable|plastic|PE|polythene)\s+(?:film|sheet(?:ing)?|cover(?:ing|s)?|wrap(?:ping)?)|贴膜|保护膜|覆膜", "protective film", None),
    (r"(?:rubber|foam|timber|felt)\s+(?:pads?|strips?|spacers?|blocks?|separators?)|(?:corner|edge)\s+protect(?:ors?|ion)|橡胶[条垫]|胶垫|软垫|护角|隔垫",
     "padding / edge protection", None),
    (r"(?<![A-Za-z])protect(?:ed|ion|s)?(?![A-Za-z])|防护", "protection", None),
    (r"(?<![A-Za-z])fragile(?![A-Za-z])|易碎", "fragile handling", None), (r"防潮|防雨", "weather protection", None), 
    (r"(?<![A-Za-z])ISPM[\s-]*(?:No\.?\s*)?15(?!\d)|(?<![A-Za-z])heat[\s-]*treat(?:ed|ment)(?!\s+(?:[\w-]+\s+){0,2}(?:glass|glazing|alumini?um|steel|"
     r"bolts?))(?![A-Za-z])|热处理",
     "ISPM 15 treatment of timber packaging", None),
    (r"熏蒸|(?<![A-Za-z])fumigat(?:ed|ion|ing)(?![A-Za-z])", "fumigation", None))
_TIMBER_RE = re.compile(r"(?<![A-Za-z])(?:timber|wood(?:en)?|crat(?:e|es|ing)|cases?|pallets?|packag\w+|packing|dunnage|ISPM)(?![A-Za-z])|木|包装|托盘", re.I)
# (one look for any of these words: most clauses have none)
_HANDLED_RE = re.compile(r"stillage|frame|rack|cage|trolley|架|" + "|".join(p for p, _, _ in _HANDLING_LABELS), re.I)
_HANDLING_LABELS = tuple((re.compile(p, re.I), re.compile(_NOT_BEFORE + "(?:" + p + ")", re.I), label, no) for p, label, no in _HANDLING_LABELS)
_FACE_RE = re.compile(r"(?:glass|panel|finished|exposed)?\s*(?:faces?|surfaces?)(?![A-Za-z])|玻璃面|表面", re.I)
# how a clause is referred to, the way the tender writes it: "4.9", "4.8.1", "Clause 12", "Part C Clause 12.3(b)", "12.3(b)"
_REF_RE = re.compile(r"^\s*(?:(?P<part>(?:Part|Section|Appendix|Annex|Schedule|Volume)\s+(?-i:[A-Z]|\d{1,2}|[IVX]{1,5}))\s*[,:\-–—]?\s*)?"
                     r"(?:(?P<word>clause|cl\.|item|para(?:graph)?|article|art\.|section(?=\s+\d+\.\d))\s*)?"
                     # ("C2.3", "A34/140": a clause number may begin with a letter)
                     r"(?P<num>\d+(?:\.\d+){0,3}|(?-i:[A-Z]{1,2}\d{0,2})(?:[./]\d{1,3}){1,3})(?P<sub>(?:\s*\((?:[a-z]{1,2}|[ivx]{1,5}|\d{1,2})\))*)(?=[\s.:)\-–—,]|$)", re.I)
# a sub-item: "(a) ...", "b) ...", "(iv) ...", "(5) ...", full-width "（5）...", "（二）...", "①..."
_ITEM_RE = re.compile(r"^\s*(?:\(?([a-z]{1,2}|[ivx]{1,5}|\d{1,2})\)(?:\s+(?=\S)|(?=[一-鿿]))|"
                      r"[（(]\s*([a-z]{1,2}|[ivx]{1,5}|\d{1,2}|[一二三四五六七八九十]{1,3})\s*[)）]\s*(?=\S)|([①-⑳])\s*(?=\S))")
# "第五条 ...", "四、运输要求", and a plain list number "3. ..." / "3、..."
_ARTICLE_RE = re.compile(r"^\s*#*\s*(第(?:[一二三四五六七八九十百零\d]{1,5}|\d{1,3}(?:\.\d{1,3}){1,3})条)(?=[\s　:：.、]|[一-鿿])")
_CN_LIST_RE = re.compile(r"^\s*#*\s*([一二三四五六七八九十]{1,3})\s*[、.．]\s*(?=\S)")
_LIST_NO_RE = re.compile(r"^\s*#*\s*(\d{1,3})\s*[.、．](?:\s+(?=\d{1,3}(?:['’]|\s?[A-Za-z一-鿿]|\s*[-–]))|\s*(?=[^\d\s]))")       # ("1. 40' HC containers ..." is item 1)
_CHAPTER_RE = re.compile(r"^\s*#*\s*(第[一二三四五六七八九十百零\d]{1,5}(?:章|部分|篇|节))\s*(.*)$")
_SECTION_LINE_RE = re.compile(r"^\s*#|^\s*(?:SECTION|PART|CHAPTER|APPENDIX|ANNEX|SCHEDULE|VOLUME)\b|^\s*第[一二三四五六七八九十百零\d]{1,5}(?:章|部分|篇|节)", re.I)
# "第四章 4.3.2 单元板块应 ...", "第四章 包装运输 4.3 ...", "Section 4 4.3.2 The Subcontractor shall ...": the chapter in front of a clause's
# own number. The line is Clause 4.3.2 and no heading; "Part C Clause 12" keeps its part, "第四章 高度 4.5 米" is no clause 4.5
_CHAPTER_THEN_CLAUSE_RE = re.compile(
    r"^\s*#*\s*(?P<chapter>第[一二三四五六七八九十百零\d]{1,5}(?:章|部分|篇|节)|(?:SECTION|CHAPTER|PART)\s+(?P<no>\d{1,2})(?![\d.]))\s*[,:：、\-–—]?\s*"
    r"(?!(?:clause|cl\.|item|para|art)(?![a-z]))(?P<title>[^\d。；;，,：:|]{0,60}?)\s*(?<![\d.])(?P<num>(?P<first>\d{1,2})(?:\.\d{1,3}){1,3})(?![\d.])"
    r"(?!\s*(?:mm|cm|m|km|kg|t|kn|kpa|mpa|hrs?|am|pm|tonnes?|%|米|吨|公斤|千克|毫米|厘米|度|万|元|倍|小时|天|日|月|年)(?![a-z]))[.、]?\s*(?=\S)(?P<rest>\D.*)$", re.I)
# "Section 4.3.2 Each loaded container ...": a clause that is called a section, no heading of a section
_DOTTED_SECTION_RE = re.compile(r"^\s*#*\s*Section\s+\d+\.\d", re.I)
# a heading line that itself asks for something: read like a clause, and listed when nothing uses it
_ASKS_RE = re.compile(r"(?<![A-Za-z])(?:shall|must)(?![A-Za-z])|(?<!供)应(?![急用力答])|须(?!知)|不得|严禁|禁止|\d\s*(?:(?:mm|cm|m|kgs?|t|tonnes?|tons?|kPa|kN|hrs?|"
                      r"hours?|days?)(?![A-Za-z])|米|吨|公斤|千克|毫米|天|小时)", re.I)
# a line that ends in ":" hands its words down to the items under it
_LEAD_IN_RE = re.compile(r"[:：]\s*[-–—]?\s*$")
_BULLET_RE = re.compile(r"^\s*[-–—•·●▪◦*]\s+(?=\S)")
# "4.3 No deliveries shall be made" / "between 7.30 am and 9.30 am.": a text file broken into lines goes on with its sentence
_BROKEN_OFF_RE = re.compile(r"(?:,|(?<![A-Za-z])(?:a|an|the|of|to|not|shall|must|be|exceed|than|between|and|or|with|in|for|by|at|from|per|is|are))\s*$", re.I)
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
    if not word and "." not in num and "/" not in num:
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
    return re.sub(r"^(?:(?:clause|cl\.|item|article|art\.)\s*)?(?:\d+(?:\.\d+){0,4}|(?-i:[A-Z]{1,2}\d{0,2})(?:[./]\d{1,3}){1,3})[.)、]?(?:\s+|(?=[一-鿿]))", "", plain, flags=re.I).strip()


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

    def near(self) -> str:
        """The numbered heading right above: "Container limits" over "(a)" and 4.9.1."""
        return self.numbered[-1][1] if self.numbered else ""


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
    reads "Loaded 40HQ container | Max gross mass: 5 t". A column headed by a limit or a refusal gives its words to its
    cells as well: "Not allowed: 20GP", "Maximum: 2 t". None when there is nothing to add (the row is then read as written)."""
    from packing_assistant.tools.tender_parse import _REFUSE_RE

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
        elif cell and head and not re.search(r"(?i)(?<![A-Za-z])no\.?\s*$", head) and (_LIMIT_RE.search(head) or _REFUSE_RE.search(head)):
            out.append(f"{head.strip(' :：')}: {cell.strip()}")             # ("Clause No" is a number, no refusal)
            changed = True
        else:
            out.append(cell)
    return " | ".join(out) if changed else None


def _number_of(ident: str) -> str:
    found = re.match(r"(?:Section\s+)?(\d+(?:\.\d+)*|[A-Z]{1,2}\d{0,2}(?:[./]\d{1,3}){1,3})", ident)
    return found.group(1) if found else ""


class _Items:
    """The clause a sub-item belongs to, with every list it stands in: "(i)" under "(b)" under 5.1 is "5.1(b)(i)" - the tender has no
    Clause 5.1(i) -, "1、" under "（二）" under "一、" is "一（二）1", "（5）..." under 4.4 is "4.4 (5)" and "①..." under "4.4 (1)" is
    "4.4 (1) ①". A mark of a style that is open already is the next item of that list, any other begins a list inside the last item."""

    def __init__(self) -> None:
        self.parent: Optional[Tuple[str, str]] = None       # (id, cite) of the last numbered clause, article or chapter
        self.open: List[Tuple[str, str, str, str]] = []     # (style, mark, id, cite) of the lists open under it, outermost first

    def set(self, ident: Optional[str], cite: str = "") -> None:
        self.parent, self.open = ((ident, cite or f"Clause {ident}") if ident else None), []
        # "12.3(b) ...": what follows stands beside or under (b)
        found = re.fullmatch(r"(.*?[^\s(])((?:\([a-z0-9]{1,5}\))+)", ident or "")
        if found and self.parent and self.parent[1].endswith(found.group(2)):
            base = (found.group(1), self.parent[1][:-len(found.group(2))])
            self.parent = base
            for mark in re.findall(r"\(([a-z0-9]{1,5})\)", found.group(2)):
                base = (f"{base[0]}({mark})", f"{base[1]}({mark})")
                self.open.append((self._style(mark), mark, *base))

    def _style(self, mark: str) -> str:
        """"(i)" is a letter only after "(h)"."""
        last = next((m for style, m, _, _ in self.open if style == "letter"), "")
        if re.fullmatch(r"[ivx]+", mark) and not (len(mark) == 1 and len(last) == 1 and ord(mark) == ord(last) + 1):
            return "roman"
        return "circled" if re.fullmatch(r"[①-⑳]", mark) else "digit" if mark.isdigit() else "letter" if mark.isascii() else "cn"

    def _enter(self, style: str) -> Optional[Tuple[str, str]]:
        """The place an item of this style stands in: the lists inside the last item of its own list end here."""
        for at, (own, _, _, _) in enumerate(self.open):
            if own == style:
                del self.open[at:]
                break
        return self.open[-1][2:] if self.open else self.parent

    def chinese(self) -> bool:
        """Whether a list "一、" is open: its items are named as Chinese tenders do, "一（二）1"."""
        return bool(self.open and self.open[0][0] == "list-cn")

    def ref(self, body: str, parent: Optional[Tuple[str, str]] = None) -> Optional[Tuple[str, str]]:
        found = _ITEM_RE.match(body)
        if not found:
            return None
        mark = (found.group(1) or found.group(2) or found.group(3)).lower()
        style = self._style(mark)
        base = self._enter(style) or parent
        wide = "（" in found.group(0) or "）" in found.group(0) or not mark.isascii()
        shown = mark if style == "circled" else f"（{mark}）" if self.chinese() else f"({mark})"
        if base is None:
            return self._named(style, mark, f"({mark})" if style != "circled" else mark, body[found.end():])
        if base[0].startswith("("):
            return self._named(style, mark, base[0].split(' "')[0] + shown, body[found.end():])
        gap = "" if self.chinese() or not (wide or style == "circled") else " "
        ident = (base[0].rstrip("、") if self.chinese() and style != "circled" else base[0]) + gap + shown
        return self._add(style, mark, ident, f"Clause {ident}" if self.chinese() else base[1] + gap + shown)

    def _add(self, style: str, mark: str, ident: str, cite: str) -> Tuple[str, str]:
        self.open.append((style, mark, ident, cite))
        return ident, cite

    def _named(self, style: str, mark: str, path: str, words: str) -> Tuple[str, str]:
        """An item under no numbered clause: its own first words say which it is."""
        words = _first_words(words)
        return self._add(style, mark, f'{path} "{words}"', f'item {path} "{words}"')

    def list_number(self, body: str) -> Optional[Tuple[str, str]]:
        """"3. ..." / "3、...": an item of the clause above when the count began at 1 under it, else an item of its own."""
        found = _LIST_NO_RE.match(body)
        chinese = None if found else _CN_LIST_RE.match(body)
        if chinese:
            ident = (chinese.group(1) + "、", f"item {chinese.group(1)}、")
            self.set(*ident)
            self.open.append(("list-cn", chinese.group(1), *ident))
            return ident
        if not found:
            return None
        number, words = int(found.group(1)), body[found.end():]
        before = next((int(mark) for style, mark, _, _ in self.open if style == "list"), 0)
        above = re.search(r"\d+", self.parent[0]) if self.parent and self.parent[0].startswith("item ") and len(self.open) == 1 else None
        if before and number == before + 1 and above and number == int(above.group(0)) + 1:
            # "item 2" with its own 1. and 2., and now "3.": the next of either. Named by its words, not by a guess
            named = f'item {number} "{_first_words(words)}"'
            self.set(named, named)
            return named, named
        if number == 1 or (before and number == before + 1) or self.chinese():
            base = self._enter("list")
            if base is not None and base[0].startswith("("):
                return self._named("list", str(number), f"{base[0].split(' ' + chr(34))[0]} {number}", words)
            if base is not None and self.chinese():
                ident = f"{base[0]}{number}"
                return self._add("list", str(number), ident, f"Clause {ident}")
            if base is not None:
                return self._add("list", str(number), f"{base[0]} item {number}", f"{base[1]}, item {number}")
        ident = (f"item {number}", f"item {number}")
        self.set(*ident)
        return ident

    def last(self) -> Optional[Tuple[str, str]]:
        """The item a line without a mark goes on with."""
        return self.open[-1][2:] if self.open else None
def _chapter_then_clause(line: str) -> Optional[Tuple[str, str]]:
    """(the chapter's title, the clause with its number) of a line that begins with the chapter in front of its number:
    "第四章 包装运输 4.3 单元板块应 ..." -> ("包装运输", "4.3 单元板块应 ..."). None for every other line."""
    if not _SECTION_LINE_RE.match(line) or re.search(r"[.．·]{6,}|…{3,}|\|", line):
        return None                                     # (a line of the contents page, a table row)
    found = _CHAPTER_THEN_CLAUSE_RE.match(line)
    if not found or (found.group("no") and int(found.group("no")) != int(found.group("first"))):
        return None                                     # "Section 5 4.3.2": cited as written
    return found.group("title").strip(" -–—:："), f"{found.group('num')} {found.group('rest').strip()}"


def _is_section_line(line: str) -> bool:
    return bool(_SECTION_LINE_RE.match(line)) and not _DOTTED_SECTION_RE.match(line)


_PAGE_LINE_RE = re.compile(r"^〔第\d+页〕$")
_SECTION_NO_RE = re.compile(r"^\s*#*\s*(?:(?P<word>SECTION|PART|CHAPTER|APPENDIX|ANNEX|SCHEDULE|VOLUME)\s+(?P<no>\d{1,2}(?:\.\d+)*|[IVX]{1,5}|[A-Z])(?![A-Za-z\d])|"
                            r"(?P<bare>\d{1,2}(?:\.\d+)*)[.、]?\s)", re.I)


def _section_label(line: str) -> str:
    """What a section is called in front of its clauses: "Section 6", "Part C", "第六章", else its title in quote marks."""
    chapter = _CHAPTER_RE.match(line or "")
    if chapter:
        return chapter.group(1)
    found = _SECTION_NO_RE.match(line or "")
    if found:
        return f"Section {found.group('bare')}" if found.group("bare") else f"{found.group('word').capitalize()} {found.group('no')}"
    words = _first_words(_title_of(line or "") or line or "")
    return f'"{words}"' if words else ""


def _marked(text: str) -> bool:
    """Whether a line carries a mark of its own list: "(a)", "3.", "一、", "- "."""
    return bool(_ITEM_RE.match(text) or _LIST_NO_RE.match(text) or _CN_LIST_RE.match(text) or _BULLET_RE.match(text))


def _keep_apart(units: List[Dict[str, Any]]) -> None:
    """One reference for one clause: where two sections both have a clause 1.2, the section stands in front ("Section 6 Clause 1.2"); two items
    of one section with the same mark (two lists "1., 2., 3.") are told apart by their first words. A reference that fits two clauses
    put the words of the one beside the answer to the other."""
    def same() -> List[List[Dict[str, Any]]]:
        by: Dict[str, List[Dict[str, Any]]] = {}
        for unit in units:
            by.setdefault(unit["clause"], []).append(unit)
        return [group for group in by.values() if len(group) > 1]

    for group in same():
        # (a line of the contents page and a bare heading set nothing: "Section 5 Clause 5.1" only where two sections have one)
        if len({u.get("section") or "" for u in group if not u.get("titled") and not re.search(r"[.．·…]{4,}|\s\d{1,3}$", u["text"])}) > 1:
            for unit in group:
                label = unit.get("section") or ""
                if label and not unit["cite"].startswith(label):
                    unit["cite"] = f"{label}{' ' if unit['cite'].startswith('Clause ') and not label.startswith(chr(34)) else ', '}{unit['cite']}"
                    unit["clause"] = unit["cite"]
    for group in same():
        own = [u for u in group if not u.get("context") and '"' not in u["clause"] and not _explicit_ref(u["text"]) and _marked(u["text"])]
        if len(own) > 1 and len({u["text"] for u in own}) > 1:
            for unit in own:
                words = _first_words(_title_of(unit["text"]) or unit["text"])
                unit["clause"], unit["cite"] = f'{unit["clause"]} "{words}"', f'{unit["cite"]} "{words}"'


def _hand_down(units: List[Dict[str, Any]]) -> None:
    """The words of a line that ends in ":" belong to the items under it, and so do a heading's that names a limit or a
    refusal: "Mass limits:" over "(a) each loaded container: 24 t gross". unit["lead"] is what an item inherits."""
    from packing_assistant.tools.tender_parse import _REFUSE_RE

    open_: List[Tuple[str, str, str]] = []              # (its own mark's style, its number, its last sentence), outermost first
    letter = ""
    above: Optional[Tuple[str, str, str]] = None        # (an unfinished sentence, its clause, its cite)
    for unit in units:
        text, number = unit["text"], unit.get("number") or ""
        near, unfinished, above = unit.pop("near", ""), above, None
        unit["under"] = near                            # the numbered heading right above: "5.4 Accessories"
        if unit.get("context"):
            continue                                    # a table row has its caption and its header
        if _is_section_line(text):
            open_ = []
            continue
        goes_on = not re.search(r"[.;:!?。；：！？)）]\s*$", text)
        if unfinished and not _explicit_ref(text) and not _ITEM_RE.match(text) and not _BULLET_RE.match(text) and (
                text[:1].islower() or _BROKEN_OFF_RE.search(unfinished[0])):
            unit["lead"], unit["clause"], unit["cite"] = unfinished
            above = (f"{unfinished[0]} {text}"[-_LOOK_BACK:], *unfinished[1:]) if goes_on else None
            continue
        if goes_on:
            begun = [s for s in _SENTENCE_RE.split(_title_of(text) or text) if s and s.strip()]
            above = ((begun[-1] if begun else text).strip()[-_LOOK_BACK:], unit["clause"], unit["cite"])
        mark = _ITEM_RE.match(text)
        said = (mark.group(1) or mark.group(2) or "").lower() if mark else ""
        if said and re.fullmatch(r"[ivx]+", said) and not (len(said) == 1 and letter and ord(said) == ord(letter) + 1):
            style = "roman"                             # "(i)" is a letter only after "(h)"
        elif mark:
            style = "digit" if said.isdigit() else "letter" if said.isascii() and said else "circled" if mark.group(3) else "cn"
            letter = said if len(said) == 1 and style == "letter" else ""
        else:
            style = "list" if _LIST_NO_RE.match(text) or _CN_LIST_RE.match(text) else "bullet" if _BULLET_RE.match(text) else ""
            letter = ""
        if style:
            # the next item of the same list stands beside the last one, not under it
            for i, (own, _, _) in enumerate(open_):
                if own == style:
                    del open_[i:]
                    break
        else:
            open_ = [o for o in open_ if o[1] and number.startswith(o[1] + ".")]
        lead = " ".join(words for _, _, words in open_)
        if not lead and near and (style or number) and (_LIMIT_RE.search(near) or _REFUSE_RE.search(near)):
            lead = near.rstrip(" :：") + ":"
        if lead:
            unit["lead"] = lead[-_LOOK_BACK:]
        if _LEAD_IN_RE.search(text) or unit.get("group"):           # "(b) Stillages" over "(i) gross weight not more than 2,000 kg each"
            last = [s for s in _SENTENCE_RE.split(_title_of(text) or text) if s and s.strip()]
            words = re.sub(r"\s+", " ", last[-1] if last else text).strip() + ("" if _LEAD_IN_RE.search(text) else ":")
            open_.append((style, number if not style else "", words[-_LOOK_BACK:]))


def _clause_units(text: str, source: Optional[str] = None) -> List[Dict[str, Any]]:
    """The tender as clauses: (id, cite, locator, text, heads).

    ``clause`` is the short id ("4.9", "4.9(a)", "4.4 (5)", "Table 4-1 row 4.9"); ``cite`` is how a statement names it,
    the way the tender does: "Clause 4.9", "Clause 4.9(a)" for an item under 4.9, "Part C Clause 12" as written, "第五条",
    "Table 4-1, row 4.9" for a table row. A paragraph without a number is cited by its first words, in quote marks -
    never by an invented "Clause L3", and not by a line number, which Word does not show. ``heads``: the titles it
    stands under. ``title``: a bare heading with its clauses below it, which asks for nothing itself. ``lead``: the words an
    item inherits from the line above its list. A structured document gives its own clause numbers (tools/tender_document.py)."""
    from packing_assistant.tools import tender_document

    where = source or "the tender"
    units: List[Dict[str, Any]] = []
    heads, items = _Headings(), _Items()
    if tender_document.is_document(text or ""):
        # a clause with its chapter in front ("第四章 4.3.2 ...") is given to the document reader as the clause it is
        chapters: Dict[str, List[Tuple[str, str]]] = {}
        lines = (text or "").splitlines()
        for n, line in enumerate(lines):
            inline = _chapter_then_clause(line)
            if inline:
                lines[n] = inline[1]
                chapters.setdefault(inline[1].split(" ", 1)[0], []).append(inline)
        doc = tender_document.read("\n".join(lines) if chapters else text or "")
        grouped: Dict[Tuple[str, int], Dict[str, Any]] = {}
        tables: Dict[str, bool] = {}
        caption = ""          # "Table 4-1 Container limits" on its own line names the rows under it
        row_no = 0
        chapter = None
        last_number = ""
        section = ""
        listing, line_before = False, 0         # below a line that ends in ":" stand its items
        article: Optional[Tuple[str, str]] = None       # "第五条", which the document reader does not count
        for piece in doc.pieces:
            if piece.chapter != chapter:
                chapter, last_number, article = piece.chapter, "", None
                section = _section_label(chapter)
                heads.section(_title_of(chapter) or chapter)
                named = _CHAPTER_RE.match(chapter or "")
                items.set(named.group(1) if named else None, named.group(1) if named else "")
                listing = False
            kind = piece.kind
            if kind == "header":
                row_no = 0              # rows without a number of their own are counted from the header: "row 1"
                continue
            body = piece.text.strip()
            number = str(piece.number or "").strip()
            # "(a) deliver on Fridays" below "5.2 The Sub-Contractor shall not:" - the document reader takes the short line for a heading
            if listing and not number and kind != "row" and (_ITEM_RE.match(body) or piece.line == line_before):
                number, kind = last_number, "text"
            listing = bool(_LEAD_IN_RE.search(body)) or (listing and kind != "row" and number == last_number)
            line_before = piece.line
            inline = next((c for c in chapters.get(number, ()) if c[1].startswith(body)), None) if number and number != last_number else None
            if inline and inline[0] and inline[0] != heads.chapter:
                heads.section(inline[0])
            # "1、板块用A字架竖放。" under "一、" and "（二）" is no clause 1 of the tender: 一（二）1
            listed = bool(re.fullmatch(r"\d{1,3}", number)) and items.open and (_LIST_NO_RE.match(body) or number == last_number == items.open[-1][1])
            if kind == "heading":
                if body == piece.chapter or _is_section_line(body):
                    if body != piece.chapter:
                        section = _section_label(body)
                        heads.section(_title_of(body) or body)
                    if not _ASKS_RE.search(_title_of(body)):
                        continue
                elif number and number != last_number and not listed:
                    heads.at(number)
                if _title_like(body) or not _title_of(body):
                    if _CN_LIST_RE.match(body) or listed:
                        items.list_number(body)         # "一、包装运输" over "（一）包装" over "1、..."
                    elif not number and _ITEM_RE.match(body):
                        items.ref(body)
                    if _CN_LIST_RE.match(body):
                        heads.numbered = []
                    heads.add("" if listed else number, _title_of(body))
                    caption, row_no = (body if _TABLE_LABEL_RE.match(body) else ""), 0
                    continue
                # "4.2.1 板块应竖直运输", "4.8 40HQ containers": short, but it asks for something - read as a clause
            if kind != "row":
                caption = body if _TABLE_LABEL_RE.match(body) else ""
                row_no = 0
            else:
                row_no += 1
            key = (piece.ref, piece.line)
            unit = grouped.get(key)
            if unit is None:
                context = ""
                read = None
                if kind == "row":
                    cells = list(piece.cells)
                    row = number or (cells[0] if cells and _ROW_REF_RE.fullmatch(cells[0] or "") else "")
                    # (the document reader calls every front table 投标人须知前附表, also where the tender does not)
                    label = caption or (piece.table if tables.setdefault(piece.table, piece.table in text) else "") or piece.heading
                    ident, cite = _table_ref(label, label, row or str(row_no), piece.line, where, piece.header)
                    context = " ".join([label or "", *piece.header])
                    read = _with_units(list(piece.header), cells)
                else:
                    if listed:
                        last_number, article = number, None
                    elif number != last_number:
                        # (the items and the text that follow under the same number keep its own title: "4.4 包装要求：")
                        if number:
                            heads.at(number)
                        last_number, article = number, None
                        if number or not items.chinese():
                            items.set(number or None)
                    explicit = _explicit_ref(body)
                    if explicit and (explicit[2] or not number):
                        ident, cite = explicit[0], explicit[1]          # "Part C Clause 12", "12.3(b)": as written
                        items.set(ident, cite)
                        article = (ident, cite) if ident.startswith("第") else None
                    else:
                        found = None if number.endswith(")") else items.ref(body) or ((items.list_number(body) or items.last()) if listed else None)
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
                near = heads.near()
                if kind != "row" and number and not _ITEM_RE.match(body) and (_LEAD_IN_RE.search(body) or _title_like(body)):
                    # "3.2 Packing, Transport and Delivery to Site" (too long for the document's own headings) and
                    # "4.4 装柜作业应满足下列要求：": what follows stands under it
                    heads.add(number, _title_of(body))
                grouped[key] = unit = {"clause": ident, "cite": cite, "locator": piece.ref, "line": piece.line, "section": section, "depth": len(items.open),
                                       "context": context, "heads": heads.text(), "number": "" if listed else number, "near": near, "parts": []}
                if read:
                    unit["read"] = read
                units.append(unit)
            unit["parts"].append(body)
        for unit in units:
            unit["text"] = " ".join(p for p in unit.pop("parts") if p)
            unit["titled"] = not unit["context"] and _title_like(unit["text"])
            if _LEAD_IN_RE.search(unit["text"]) and not unit["context"]:
                unit["lead_in"] = True
    else:
        caption = section = ""
        titled: Optional[Tuple[str, str, str]] = None       # "5.1 Containers" on a line of its own: the paragraphs right below it are Clause 5.1
        header: Optional[List[str]] = None
        table_caption, table_line, row_no = "", 0, 0
        for n, raw in enumerate((text or "").splitlines(), 1):
            line = raw.strip()
            if _PAGE_LINE_RE.match(line):
                continue                        # "〔第2页〕" is the PDF reader's own mark, no line of the tender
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
                titled = None
                units.append({"clause": ident, "cite": cite, "locator": f"L{n}", "line": n, "text": line, "heads": heads.text(), "section": section,
                              "context": " ".join([table_caption, *header]), "read": _with_units(header, cells)})
                continue
            header = None
            inline = _chapter_then_clause(line)
            if inline:
                # "第四章 包装运输 4.3 单元板块应 ...": Clause 4.3 under that chapter
                line = inline[1]
                if inline[0] and inline[0] != heads.chapter:
                    heads.section(inline[0])
            title = _title_like(line)
            number = ""
            if _is_section_line(line):
                # a new section: "(a)" below it is not under the last clause
                section, titled = _section_label(line), None
                heads.section(_title_of(line) or line)
                named = _CHAPTER_RE.match(line)
                items.set(named.group(1) if named else None, named.group(1) if named else "")
                explicit = _explicit_ref(re.sub(r"^#+\s*", "", line))
                ident, cite = (named.group(1), named.group(1)) if named else (_CN_LIST_RE.match(line) and items.list_number(line)) or _by_words(line)
                if explicit:
                    ident, cite = explicit[0], explicit[1]
                    items.set(ident, cite)
                    number = _number_of(ident)
            else:
                explicit = _explicit_ref(line)
                if explicit:
                    ident, cite = explicit[0], explicit[1]
                    items.set(ident, cite)
                    number = _number_of(ident)
                    if number:
                        heads.at(number)
                else:
                    named = items.ref(line) or items.list_number(line)
                    if not named and titled and not title and not _BULLET_RE.match(line):
                        ident, cite, number = titled
                    else:
                        titled = None
                        ident, cite = named or _by_words(line)
                if explicit:
                    titled = (ident, cite, number) if title and number else None
            unit = {"locator": f"L{n}", "line": n, "text": line, "context": "", "section": section, "title": title if _is_section_line(line) else None}
            unit.update(clause=ident, cite=cite, heads=heads.text(), near=heads.near(), number=number, titled=title, depth=len(items.open))
            if title and not unit.get("title") and not _ITEM_RE.match(line) and not _TABLE_LABEL_RE.match(line):
                heads.add(number, _title_of(line))
            elif number and _LEAD_IN_RE.search(line):
                heads.add(number, _title_of(line))          # "4.4 装柜作业应满足下列要求：" - its items are about 装柜 too
            if _LEAD_IN_RE.search(line):
                unit["lead_in"] = True
            caption = line if len(line) <= 80 else ""
            units.append(unit)
    # a bare heading asks for nothing when its own clauses follow it ("4.3 集装箱运输" over 4.3.1, "4.9 Container limits"
    # over (a)); alone, it stays a line a person reads. A short line without a number may be a heading ("Upright transport"): what it
    # names is still read, it only makes no "not placed" row. An item of a list is no heading, however short: "(a) deliver on Fridays"
    # under "The Sub-Contractor shall not:" is a requirement - only "(b) Stillages" over "(i) ..." names what follows
    units = [u for u in units if u.get("text")]
    listing = False                                             # below a line that ends in ":" a short line is one of its items
    for unit, after in zip(units, [*units[1:], {}]):
        marked, below = not unit.get("context") and _marked(unit["text"]), after.get("number") or ""
        deeper = bool(after) and not after.get("context") and after.get("depth", 0) > unit.get("depth", 0) and _marked(after["text"])
        if unit.get("titled") and not unit.get("title"):
            own = unit.get("number") or ""
            unit["title"] = bool(own and not (marked and not _explicit_ref(unit["text"])) and (below.startswith(own + ".") or (after and (
                _ITEM_RE.match(after["text"]) or (after["clause"] == unit["clause"] and not after.get("context"))))))
        if unit.get("titled") and marked and deeper:
            unit["group"] = unit["title"] = True
        elif unit.get("titled") and not marked and not unit.get("number") and not listing:
            unit["name_only"] = True
        listing = bool(unit.get("lead_in") or (listing and not unit.get("context") and not _explicit_ref(unit["text"]) and not _is_section_line(unit["text"])))
    _keep_apart(units)
    _hand_down(units)
    return units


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
        unit = re.sub(r"\s+", " ", m.group("unit").lower())
        if unit.startswith("pound"):
            # "pay up to 5,000 pounds per container per day" is money: a pound is a mass only in a sentence about mass
            if money is None:
                money = bool(_MONEY_RE.search(text)) or not _MASS_WORD_RE.search(text)
            if money:
                continue
        start, end = m.start(), m.end()
        if m.group("part"):
            number += _PARTS[m.group("part").strip()]
        broken = _FRACTION_RE.search(text, max(0, start - 12), start) if number in (2, 4) and text[start - 1:start] in ("/", " ") else None
        if broken:
            number, start = float(broken.group(1) or 0) + int(broken.group(2)) / number, broken.start()     # "1 1/2 tonnes"
        if unit == "吨" and text[end:end + 1] == "半":
            number, end = number + 0.5, end + 1                 # "1吨半"
        read.append((_in_kg(number, unit), start, end))
    for m in _WORD_MASS_RE.finditer(text) if _may_be_spelt(text) else ():
        spelt = _spelt(m) if not m.group("unit").lower().startswith("pound") else None         # ("five thousand pounds" is money)
        if spelt is not None and not any(a < m.end() and m.start() < b for _, a, b in read):
            read.append((_in_kg(spelt, re.sub(r"\s+", " ", m.group("unit").lower())), m.start(), m.end()))
    read.sort(key=lambda item: item[1])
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


def _in_kg(number: float, unit: str) -> float:
    """A figure with its unit in kg (pounds and short / long tons are converted)."""
    if unit in _IMPERIAL_KG:
        return round(number * _IMPERIAL_KG[unit], 1)
    return round(number * 1000.0, 3) if unit in _TONNES or unit.startswith("metric") else number


# (most tenders write no mass in words: a look for the words first keeps the reader quick)
_SPELT = {*_ONES, *_TENS, "hundred", "thousand", "half", "½", "¼", "¾", ")", "）"} - {"zero"}


def _may_be_spelt(text: str) -> bool:
    low = text.lower()
    return not _SPELT.isdisjoint(re.findall(r"[a-z]+|[½¼¾)）]", low)) or "than a" in low or "exceed a" in low


def _spelt(m: "re.Match[str]") -> Optional[float]:
    """The number of a mass written in words: "one and a half" -> 1.5, "one (1)" -> 1, "half a" -> 0.5. None where the words and
    the figure beside them do not agree ("one (10) tonnes"): nobody knows which is meant."""
    if m.group("bare"):
        return _PARTS[m.group("bare")]
    if m.group("part"):
        return 0.5
    said = None
    if m.group("words"):
        total = part = 0
        for word in re.findall(r"[a-z]+", m.group("words").lower()):
            if word == "thousand":
                total, part = total + (part or 1) * 1000, 0
            elif word == "hundred":
                part = (part or 1) * 100
            elif word != "and":
                part += _ONES.get(word) or _TENS.get(word) or 0
        said = total + part + (0.5 if m.group("half") else 0)
    if m.group("digits"):
        figure = _number(m.group("digits"))
        return figure if said is None or abs(figure - said) < 0.01 else None
    return 1.0 if said is None else said            # "more than a tonne"


def _has_mass(text: str) -> bool:
    return bool(_MASS_RE.search(text) or _WORD_MASS_RE.search(text))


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


def _spaces(found: "re.Match[str]") -> str:
    """Blanks in place of what was found: the figures and nouns behind it keep their positions."""
    return " " * len(found.group(0))


def _own_part(said: str, start: int) -> Tuple[int, str]:
    """The figure's own part of the sentence, up to the figure at ``start``: (where it begins, its words)."""
    cut = 0
    for m in _BREAK_RE.finditer(said, 0, start):
        cut = m.end()
    return cut, said[cut:start]


def _governed(said: str, start: int, end: int, carried: bool = False) -> bool:
    """Whether a limit word stands at this figure: in its own part of the sentence ("carry up to 1,500 kg"), at the figure
    ("16 t and below"), or before it when that part says nothing of its own ("..., and each crate 1.5 t"; ``carried``: before
    the semicolon). "Stillages weigh 250 kg and carry ...", "the stillages (250 kg)" and "tare 250 kg" state a mass."""
    cut, own = _own_part(said, start)
    if _EMPTY_RE.search(_COUNTS_EMPTY_RE.sub(" ", own)) or _WEIGHS_ABOUT_RE.search(own):
        return False
    if _LIMIT_RE.search(own) or _LIMIT_BEFORE_RE.search(own[-60:]) or _LIMIT_AFTER_RE.match(said, end):
        return True
    if cut and said[cut - 1] in "(（":
        label = _own_part(said, cut - 1)[1]             # "weight limit per container (24 t)", not "the stillages (250 kg)"
        return bool(_LIMIT_RE.search(label)) and not _mass_figures(label)
    if _STATES_RE.search(own) and not _GOES_ON_RE.match(own):
        return False
    return carried or bool(_LIMIT_RE.search(said, 0, cut) or _LIMIT_ALONE_RE.match(said, end))


def _no_limit_of_one(said: str, cut: int, start: int, end: int, since: int = 0) -> bool:
    """Whether the words beside a figure (its own part begins at ``cut``, the figure before it ends at ``since``) make it something
    else than the limit of one thing: a tolerance ("the difference between the declared and the actual weight"), a test load, a
    share, a price, the mass of a whole floor or of several things together, or a class of things."""
    own = said[cut:start]
    if _OTHER_FIGURE_RE.search(own) or _DEVIATION_RE.search(said, since, start) or _SHARE_AFTER_RE.match(said, end) or _ON_TOP_RE.search(own):
        return True
    if _CLASS_CN_RE.match(said, end) and not re.search(r"[仅只限才准禁]|方可|允许|不[得可]", said):
        return True
    nouns = [n for n in _SUBJECT_RE.finditer(own) if n.lastgroup != "other"]
    if _TOGETHER_RE.search(own) and _TOGETHER_RE.search(_without_contents(own)) and not _TRAILING_EACH_RE.match(said, end) \
            and not any(_quantified(own, n.start()) == "each" for n in nouns):
        return True
    then = _CLASS_AFTER_RE.match(said, end) if nouns and not _FINITE_RE.search(own, nouns[-1].end()) else None
    return bool(then) and (then.group("modal").lower() in ("may", "can") or not _LIMIT_NOT_RE.search(own))


def _understood(sentence: str) -> str:
    """The sentence without the "not"s the reader knows: of a limit ("shall not exceed", "no crate shall weigh more than",
    "over 10 t shall not enter"), of the tare, of "unless otherwise agreed". A "not" that is left turns the sentence round."""
    if not _NEG_RE.search(sentence) and not _LEFT_OUT_RE.search(sentence):
        return sentence                 # (most sentences: nothing to understand)
    out = sentence
    for known in (_SURE_LIFT_RE, _EXCL_TARE_RE, _NO_SUBJECT_UPPER_RE, _LIMIT_NOT_RE, _LEAVES_OUT_RE):
        out = known.sub(_spaces, out)
    return _REJECT_OVER_RE.sub(_spaces, out) if _POSITIVE_COMPARISON_RE.search(sentence) else out


def _lifted(sentence: str) -> bool:
    """Whether the sentence lifts a rule or binds it to a condition: an exception is no limit."""
    if not _LIFT_RE.search(sentence):
        return False
    for known in (_SURE_LIFT_RE, _EXCL_TARE_RE, _LIMIT_NOT_RE, _NO_SUBJECT_UPPER_RE):
        sentence = known.sub(" ", sentence)
    return bool(_LIFT_RE.search(sentence))


def _quantified(text: str, at: int) -> str:
    """"each" (each, every, any, no, per, 每, 单), "a" (a, one) or "": how the noun at ``at`` is brought in."""
    if text[at:at + 1] in ("每", "单"):
        return "each"
    before = text[max(0, at - 40):at]
    found = _EACH_BEFORE_RE.search(before)
    if not found or _SUBJECT_RE.search(before, found.start()):
        return ""                       # "each container of panels": "each" is the container's
    return "a" if found.group("weak") else "each"


def _said_of(text: str, noun: "re.Match[str]") -> bool:
    """Whether the figure behind ``text`` is said of this noun alone: "crates of not more than 2 t", "a crane rated 50 t"."""
    tail = text[noun.end():]
    if _has_mass(tail) or re.match(r"\s*[:：|]", tail):
        # another figure stands between ("板块单重不超过400公斤，连架总重不超过 ..."), or the figure is said of the whole label
        # before a colon ("loaded pallet with panels: max. 1 t")
        return False
    if not noun.group(0).isascii():
        return bool(re.match(r"\s*的?(?:单重|单块|每块|单件|每件|各)", tail))
    return bool(_RELATIVE_RE.match(tail)) or not _FINITE_RE.search(tail)


def _without_contents(text: str) -> str:
    """The words before a figure without the nouns the figure does not weigh: what a holder holds ("a stillage loaded with
    panels", "each crate shall contain panels ... and shall not exceed", "每个 A 字架连同板块", "the mass of panels on each
    stillage"), a noun that only says which one ("A-frame stillage", "container lashing point") and the place of a fitting
    ("the lashing rings of each container"). Blanks stand in their place."""
    nouns = list(_SUBJECT_RE.finditer(text))
    if len(nouns) < 2:
        return text
    piece = [bool(_PIECE_RE.fullmatch(n.group(0))) for n in nouns]
    each = [_quantified(text, n.start()) for n in nouns]
    gone: set = set()
    for i, noun in enumerate(nouns):
        group = noun.lastgroup
        if i + 1 < len(nouns):
            after = nouns[i + 1]
            link = text[noun.end():after.start()]
            if re.fullmatch(r"\s*|['’]s?\s+", link):
                if piece[i + 1] and not piece[i] and group != "other":
                    gone.add(i + 1)                                     # "stillage units", "每架板块"
                elif after.lastgroup == "other" or group == after.lastgroup == "package":
                    gone.add(i)                                         # "container lashing point", "A-frame stillage", "单件木箱"
            elif group == "other" and after.lastgroup != "other" and _PLACE_LINK_RE.fullmatch(link):
                gone.add(i + 1)                                         # "the lashing rings of each container"
            elif piece[i] and each[i] != "each" and not piece[i + 1] and after.lastgroup != "other" and _HELD_LINK_RE.fullmatch(link) and (
                    each[i + 1] == "each" or (each[i + 1] and re.search(r"(?i)(?:mass|weight|load|tonnage)\s+of\s+(?:[\w'’-]+\s+){0,3}$", text[:noun.start()]))):
                gone.add(i)                                             # "the mass of panels on each stillage"
            elif piece[i] and not piece[i + 1] and after.lastgroup == "package" and not _LIFT_WORD_RE.search(after.group(0)) and _JOINED_LINK_RE.fullmatch(link):
                gone.add(i)                                             # "板块连同运输架的总重"
        if i in gone or each[i] == "each" or not (piece[i] or group == "package"):
            continue
        holder = next((j for j in range(i - 1, -1, -1) if j not in gone and not piece[j] and nouns[j].lastgroup != "other"), None)
        if holder is None or (not piece[i] and nouns[holder].lastgroup != "vehicle" and not (
                _LIFT_WORD_RE.search(nouns[holder].group(0)) and not _LIFT_WORD_RE.search(noun.group(0)))):
            continue
        link = text[nouns[holder].end():noun.start()]
        if piece[i] and nouns[holder].lastgroup == "package" and not _LIFT_WORD_RE.search(nouns[holder].group(0)) and _WITH_LINK_RE.fullmatch(link):
            gone.add(i)                                                 # "Rack + panels ≤ 2T"
            continue
        last = re.split(r"[,，;；:：]", link)[-1]
        joined = _HOLDS_RE.search(last) if piece[i] else re.search(r"(?i)(?<![A-Za-z])(?:with|of|carr(?:y|ies|ying)|transporting|hauling|"
            r"loaded)(?![A-Za-z])|装|载|运", last)
        total = re.search(r"(?i)total|combined|aggregate|总|合计", last + text[noun.end():noun.end() + 4])
        if re.fullmatch(r"塔吊|起重|吊", nouns[holder].group(0)) and each[holder] != "each":
            continue                                                    # "吊装板块": the panel is lifted, it is no lift's contents
        if (joined or (total and not noun.group(0).isascii())) and (last == link or each[holder] == "each") and (total or not _said_of(text, noun)):
            gone.add(i)
    for i in gone:
        text = text[:nouns[i].start()] + " " * (nouns[i].end() - nouns[i].start()) + text[nouns[i].end():]
    return text


_BEGINS_RE = re.compile(r"\s*(?:(?!(?:with|of|for|its|in|on|and|or)\s)[\w'’-]+\s+){0,2}", re.I)


def _named(before: str, nouns: Sequence["re.Match[str]"], frame: Optional["re.Match[str]"] = None) -> Tuple[str, ...]:
    """The packages a limit is about, by name: the noun the figure is said of, else the one after "each" / "no", else - when
    "panels packed in crates" may mean either - every noun that could be meant, the holder first. A list ("any crate or
    stillage") counts as a whole."""
    last, own = nouns[-1], 0
    pick = last if _said_of(before, last) else frame
    if pick is None and len(nouns) > 1:
        cut = _own_part(before, len(before))[0]
        if last.start() >= cut and nouns[-2].end() <= cut and _BEGINS_RE.fullmatch(before, cut, last.start()):
            pick, own = last, cut                                       # "when packed in stillages, panels shall not exceed 500 kg"
    chosen = list(nouns)
    if pick is not None:
        listed = next((m.span() for m in _SUBJECT_LIST_RE.finditer(before, own) if m.start() <= pick.start() < m.end()), pick.span())
        chosen = [n for n in nouns if listed[0] <= n.start() < listed[1]]
    elif _has_mass(before):
        # "塔吊起重量1.5吨，故每架总重 ...": the noun behind the last figure; "the stillage, with panels of up to 300 kg each, shall
        # not exceed": the panels have their figure
        done = max(m.end() for known in (_MASS_RE, _WORD_MASS_RE) for m in known.finditer(before))
        ends = [n.start() for n in nouns[1:]] + [len(before)]
        chosen = [n for n in nouns if n.start() >= done] or [n for n, stop in zip(nouns, ends) if not _has_mass(before[n.end():stop])] or chosen
    words = dict.fromkeys(n.group(0).lower() for n in chosen)
    return tuple(sorted(words, key=lambda w: bool(_PIECE_RE.fullmatch(w))))


def _subject(sentence: str, at: int, end: Optional[int] = None,
             kinds: Optional[set] = None, since: int = 0) -> Tuple[Optional[str], Tuple[str, ...]]:
    """What a mass figure at ``at`` limits - "container", "package" or "vehicle" (None: the sentence does not say) -
    and the names of the packages. A subject named right after the figure ("20 t per container, 2 t per
    crate", "10 t of panels per container") comes first, then a trailing "each" (the sentence's first subject), then the
    contents of a container ("the mass of panels in each container"), then a frame that names it before the figure ("the
    gross mass of each loaded container", "per stillage", "each delivery truck", "container weight"); failing all, the
    nearest subject noun before the figure, then after. The holder counts, not what it holds (_without_contents).
    A limit shared by a package and a container ("any crate, stillage or container"), a container named only near a crane, a
    stillage or a truck, and a figure said of a lashing ring, a platform or "per day" are no reading at all: None, and a
    person reads it. ``kinds``: the subject kinds of the whole sentence, when the caller already has them. ``since``: the end of
    the limit before this one: a subject named after it begins its own relation."""
    if end is not None:
        after = _AFTER_FIGURE_RE.match(sentence, end) or _LIMIT_OF_RE.match(sentence, end)
        if not after and not _SUBJECT_RE.search(sentence, max(since, _own_part(sentence, at)[0]), at):
            after = _FOR_HOLDER_RE.match(sentence, end)
        if after:
            found = _SUBJECT_RE.search(after.group("holder"))
            if found:
                return found.lastgroup, (found.group(0).lower(),)
        if _PER_OTHER_RE.match(sentence, end):
            return None, ()
    # only the words shortly before the figure are read (see _LOOK_BACK); the window starts at a word boundary
    start = max(0, at - _LOOK_BACK)
    before = sentence[start:at]
    if start:
        before = before[len(re.match(r"\S*", before).group(0)):]
    # A later figure with a new subject starts its own relation. Keep the bounded window, but do not let an earlier "mass of
    # each container" capture ", and no crate ... 2 t" or ", while the crane ... 2 t". An included crate or stillage is
    # cargo, not a newly stated limit subject.
    if since > start and _SUBJECT_RE.search(_INCLUDED_RE.sub(" ", sentence[since:at])):
        before = sentence[since:at]
    before = _without_contents(before)
    subjects = list(_SUBJECT_RE.finditer(before))
    if not subjects:
        # nothing before the figure: the noun after "per", "each", else the first - but not the goods the figure weighs
        stop = end if end is not None else at
        rest = sentence[stop:stop + _LOOK_BACK]
        goods = _OF_CARGO_RE.match(rest)
        rest = _without_contents(" " * goods.end() + rest[goods.end():] if goods else rest)
        nouns = list(_SUBJECT_RE.finditer(rest))
        pick = next((n for n in nouns if _quantified(rest, n.start()) == "each"), None)
        if pick is None and nouns and (_quantified(rest, nouns[0].start()) or not _FINITE_RE.search(rest, 0, nouns[0].start())):
            pick = nouns[0]             # (behind a verb with "a" only: "scales with a capacity of 3 t are available for stillages")
        return (pick.lastgroup, (pick.group(0).lower(),)) if pick else (None, ())

    groups = {m.lastgroup for m in subjects} - {"other"}

    def mixed_list(word: "re.Match[str]") -> bool:
        # the subject is one of "a crate, stillage or container": a package and a container share the limit
        for listed in _MIXED_LIST_RE.finditer(before) if len(groups) > 1 else ():
            if listed.start() <= word.start() < listed.end():
                kinds = {m.lastgroup for m in _SUBJECT_RE.finditer(listed.group(0))}
                if "container" in kinds and len(kinds) > 1:
                    return True
        return False

    # "..., including stillages and dunnage, ...": what a limit includes does not stand between its subject and the figure
    included = [m.span() for m in _INCLUDED_RE.finditer(before)]

    def between(first: "re.Match[str]") -> bool:
        return any(m.lastgroup not in (first.lastgroup, "other") for m in subjects
                   if m.start() >= first.end() and not any(a <= m.start() < b for a, b in included))

    packages = [m for m in subjects if m.lastgroup == "package"]
    last = subjects[-1]
    if last.lastgroup == "other" and (_said_of(before, last) or re.match(r"\s*[:：|]", before[last.end():])):
        return None, ()                # "each stillage has four lifting lugs of 1 t"
    if end is not None and _TRAILING_EACH_RE.match(sentence, end):
        # "Crates delivered in containers shall weigh no more than 1,500 kg each": "each" is the sentence's subject.
        # "Each container shall carry stillages of 2 t each": a stillage stands between - a person reads it.
        # "Crates shall not exceed 2 t each and containers shall not exceed 24 t each": the subject of the figure's own
        # part of the sentence (after the last ", ; and but"), not the sentence's first - a list of subjects ("crates
        # and stillages") is no break. "Panels shall be packed in crates of not more than 2 t each": the crates
        lists = [m.span() for m in _SUBJECT_LIST_RE.finditer(before)]
        cut = 0
        for m in _CONJUNCT_RE.finditer(before):
            if not any(a <= m.start() < b for a, b in lists):
                cut = m.end()
        own = [m for m in subjects if m.start() >= cut and m.lastgroup != "other"]
        first = own[0] if own else subjects[0]
        if (first.lastgroup == "container" and between(first)) or mixed_list(first):
            return None, ()
        if last.lastgroup == "package" and _said_of(before, last):
            return "package", _named(before, packages, last)
        return first.lastgroup, _named(before, [m for m in packages if m.start() >= first.start()], first) if first.lastgroup == "package" else ()
    contents = list(_CONTENTS_OF_CONTAINER_RE.finditer(before)) if len(groups) > 1 else []
    if contents:
        holder = [m for m in _SUBJECT_RE.finditer(before, contents[-1].start(), contents[-1].end())][-1]
        if not between(holder):
            return "container", ()
    for index, frame in enumerate(_SUBJECT_FRAMES):
        hits = list(frame.finditer(before))
        if hits:
            named = None
            for m in _SUBJECT_RE.finditer(before, hits[-1].start(), hits[-1].end()):
                named = m
            if named is not None:
                if index == 1 and named.lastgroup == "container" and between(named):
                    # "each container shall be lifted by a crane rated 50 t", "each container shall carry no more than 8
                    # stillages of 2 t": "each" names the container, but a crane, a stillage or a truck stands between it
                    # and the figure. Read as a container limit it would be "covered" by any plan - the tool does not
                    # guess whose limit it is, a person reads it
                    return None, ()
                if mixed_list(named):
                    return None, ()
                if last.lastgroup not in (named.lastgroup, "other") and _said_of(before, last):
                    return None, ()    # "each truck shall carry one container of max. 24 t"
                return named.lastgroup, _named(before, packages, named) if named.lastgroup == "package" else ()
    if mixed_list(last) or subjects[0].lastgroup == "other":
        return None, ()                # "the platform where stillages are placed is limited to 3 t"
    last = [m for m in subjects if m.lastgroup != "other"][-1]
    if last.lastgroup == "package" and len(groups) > 1 or groups == {"package", "vehicle"}:
        # no frame names it, and both a package and a container (or a truck) stand before the figure: a person reads it
        return None, ()
    if kinds is None:
        kinds = _subject_kinds(_SUBJECT_RE.finditer(sentence))
    if last.lastgroup == "container" and ("vehicle" in kinds or "lift" in kinds):
        # "the mobile crane ... for container offloading is limited to 8 tonnes", "the prime mover and trailer with a
        # loaded 40HQ shall not exceed 40 t": whose limit is it? A crane's or a truck's would pass any container, so
        # the tool does not guess - a person reads it
        return None, ()
    return last.lastgroup, _named(before, packages) if last.lastgroup == "package" else ()


def _basis(sentence: str, end: Optional[int] = None, clean: str = "") -> str:
    """What a container limit counts: "cargo", "gross" (with the empty container) or "unstated". ``end``: where the figure ends;
    ``clean``: the sentence without the "not"s the reader knows (_understood)."""
    if (end is not None and _PLUS_TARE_RE.match(sentence, end)) or (_LEFT_OUT_RE.search(sentence) or _NEG_RE.search(sentence)) and _EXCL_TARE_RE.search(sentence):
        return "cargo"
    if _TARE_PART_RE.search(sentence):
        for part in _BREAK_RE.split(clean or _understood(sentence)):
            if _TARE_PART_RE.search(part) and (_NEG_RE.search(part) or _LEFT_OUT_RE.search(part)):
                return "unstated"       # the tare beside a "not" the reader does not know: it does not guess which way
    if _TARE_RE.search(sentence):
        return "gross"
    if _CARGO_BASIS_RE.search(sentence) or (end is not None and _OF_CARGO_RE.match(sentence, end)):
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
    if not _POSITIVE_COMPARISON_RE.search(sentence):
        return True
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


# a container that is an office, a store or a bin ships nothing: "Site offices shall be 20 ft containers", "refuse containers"
_OTHER_USE_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:site|field|project|temporary)\s+offices?|office\s+(?:containers?|cabins?|units?|accommodation)|container(?:i[sz]ed)?\s+offices?|"
    r"(?:site|material|tool|general|temporary)\s+stores?|stor(?:e|age)\s+containers?|containers?\s+(?:(?:used|serving)\s+)?(?:as|for)\s+(?:(?:an?|the|"
    r"use\s+as|temporary|site)\s+){0,3}"
    r"(?:offices?|stores?|storage|toilets?|canteens?|workshops?|welfare|refuse|waste|debris)|toilets?|canteens?|rest\s+(?:areas?|rooms?)|welfare\s+facilit\w+|"
    r"(?:workers['’]?|labour)\s+(?:quarters|accommodation|dormitor\w+)|dormitor(?:y|ies)|first[\s-]aid|guard\s?(?:house|room)s?|"
    r"refuse\s+(?:containers?|bins?|skips?|chutes?|collection|disposal|rooms?)|"
    r"(?:for|of)\s+refuse|rubbish|garbage|waste|debris|trash|skips?|bins?)(?![A-Za-z])|办公|宿舍|厕所|卫生间|垃圾|废料|废弃物|食堂|工具(?:房|间|柜)|休息(?:室|区)|值班|门卫|岗亭|活动房|临建", re.I)
_GOODS_RE = re.compile(r"(?<![A-Za-z])(?:panels?|cargo|goods|glass|glazing|glazed|fa[cç]ades?|curtain|cladding|crates?|stillages?|shipments?|"
                       r"shipp?(?:ed|ing)?)(?![A-Za-z])|板块|构件|幕墙|玻璃|货物|装运|发货", re.I)
_BESIDE_RE = re.compile(r"(?:(?<![A-Za-z])(?:to|at|near|beside|behind|opposite|from|by|past|of|outside)\s+(?:the\s+)?(?:[\w'’]+\s+){0,2}|"
                        r"[在到至于近旁离][^，,。；;]{0,4})$", re.I)


_OTHER_USE_HINT_RE = re.compile(r"offic|stor[ea]|toilet|canteen|workshop|rest |welfare|quarter|dormitor|first|guard|refuse|rubbish|garbage|waste|"
                                r"debris|trash|skip|bin|"
                                r"办公|宿舍|厕所|卫生间|垃圾|废|食堂|工具|休息|值班|门卫|岗亭|活动房|临建")


def _other_use(sentence: str) -> bool:
    """Whether the containers of this sentence are offices, stores or bins and carry no panels. "... at the gate next to the
    site office" only names a place, and a sentence about the goods as well is read as one about shipping."""
    if not _OTHER_USE_HINT_RE.search(sentence.lower()) or _GOODS_RE.search(sentence):
        return False
    return any(not _BESIDE_RE.search(sentence[max(0, m.start() - 40):m.start()]) for m in _OTHER_USE_RE.finditer(sentence))


# Whose limit it is: the plan packs panels. A pallet of sealant, a box of fixings, a gondola, the mini crane that hangs the panels: a limit on
# these says nothing about the stillages, and one of them alone gave 8 containers for 2. It goes to a person instead
_OTHER_GOODS_RE = re.compile(
    r"(?<![A-Za-z])(?:sealants?|silicone|fixings|fixing\s+(?:materials?|items?)|fasteners?|brackets?|accessor(?:y|ies)|ancillar(?:y|ies)|loose\s+(?:items?|parts?|"
    r"materials?|goods|components?|"
    r"pieces?)|small\s+(?:items?|parts?)|sundr(?:y|ies)|consumables?|tools?|gaskets?|bolts?|screws?|hardware|ironmongery|embeds?|cast-in\s+\w+|insulation|"
    r"flashings?|spare\s+parts?|spares|steelwork|canop(?:y|ies))(?![A-Za-z])|密封胶|结构胶|耐候胶|硅胶|胶水|配件|"
    # (附件三 is an annex, 运输工具 a lorry)
    r"(?<![见本该])附件(?=[、，和及与等]|应|须|采用|用|装|包装|单独|随)|零件|五金|螺栓|螺丝|辅材|辅料|埋件|转接件|连接件|挂件|散件|散装|零星|小件|(?<!运输)(?<!装卸)(?<!吊装)(?<!起重)(?<!绑扎)(?:工具|机具)|"
    r"耗材|保温棉|岩棉", re.I)
_PANEL_GOODS_RE = re.compile(r"(?<![A-Za-z])(?:panels?|units?|modules?|glass|glazing|glazed|fa[cç]ades?|curtain|cladding)(?![A-Za-z])|板块|单元|幕墙|玻璃|构件|面板", re.I)
# ... and what a stillage takes along or is closed with is no other goods: "each stillage, including brackets and dunnage", "每架连同板块及配件",
# "crates closed with screws"
_TAKEN_ALONG_RE = re.compile(r"(?<![A-Za-z])(?:including|incl\.?|inclusive\s+of|complete\s+with|together\s+with|along\s+with|plus|(?:and|with)\s+(?:its|their|the|all|any))\s"
                             r"[^,;.()|]{0,80}|(?<![A-Za-z])(?:(?:closed|fixed|fastened|secured|screwed|joined|assembled|opened|held|lined|"
                             r"made)\s+(?:\w+\s+){0,3}?(?:with|by|using|of|from)|without|using)\s"
                             r"[^,;.()|]{0,40}|(?:含|连同?|包括|以及|及|和)[^，,。；;|]{0,16}", re.I)
_CARRIER_RE = re.compile(r"(?<![A-Za-z])(?:stillages?|a[-‐–\s]frames?|(?<!flat )(?<!flat-)racks?|crates?|" + _EN_BOX + r"|pallets?|cages?|cassettes?|trolleys?|packages?|" + _EN_CARRIER
                         + r")(?![A-Za-z])|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|[每单整]架|" + _CN_CARRIER + r"|木箱|包装箱|铁箱|托盘|每托", re.I)
_UPKEEP_RE = re.compile(r"(?<![A-Za-z])(?:gondolas?|building\s+maintenance\s+units?|BMUs?|suspended\s+(?:\w+\s+)?platforms?|davits?|window[\s-]cleaning|rope\s+access|"
                        r"scaffold\w*|"
                        r"mast[\s-]climb\w*|(?:working|access)\s+platforms?|cherry\s+pickers?|(?:scissor|boom)\s+lifts?|MEWPs?|passenger\s+(?:lifts?|hoists?))(?![A-Za-z])|"
                        r"吊篮|擦窗机|蜘蛛人|曲臂|升降车|升降平台|高空作业|脚手架|客梯|清洗", re.I)
_INSTALLER_RE = re.compile(r"(?<![A-Za-z])(?:monorails?|(?:mini|spider|floor|glazing)[\s-]?cranes?|robots?|vacuum\s+\w+|suction\s+\w+|winch(?:es)?|chain\s+blocks?|cradles?|"
                           r"install\w*|erect(?:s|ed|ing|ion)?|hung)(?![A-Za-z])|单轨|蜘蛛吊|蜘蛛车|小吊车|小型吊|迷你吊|卷扬机|葫芦|炮车|吸盘|安装|就位", re.I)
_INSTALL_HEAD_RE = re.compile(r"(?<![A-Za-z])(?:install\w*|erection|maintenance|access\s+equipment|clean\w*)(?![A-Za-z])|安装|维护|维修|清洗", re.I)
_UNLOADS_RE = re.compile(r"(?<![A-Za-z])(?:(?:un|off)[\s-]?load\w*|deliver\w*|containers?|trucks?|lorr(?:y|ies))(?![A-Za-z])|卸|到货|集装箱|货车|送货", re.I)
# "the container including prime mover and trailer": a vehicle's figure
_WITH_VEHICLE_RE = re.compile(r"(?:(?<![A-Za-z])(?:includ\w+|incl\.?|inclusive\s+of|with|plus|and|on(?=\s+(?:its|their|chassis)(?![A-Za-z])))\s+|[+&]\s*)(?:(?:the|"
                              r"its|their|an?|any)\s+)?"
                              r"(?:(?!(?:by|on|in|from|to|each|every|no|shall|is|are)\s)[\w-]+\s+){0,2}?(?:"
                              r"trucks?|lorr(?:y|ies)|trailers?|prime\s+movers?|tractors?|chassis|vehicles?)(?![A-Za-z])|"
                              r"(?:含|连|包括|及|和|与|加)[^，,。；;]{0,6}?(?:拖车|车头|牵引车|挂车|车辆|货车|卡车|板车|底盘)", re.I)
_THEN_VEHICLE_RE = re.compile(r"[\s,，(（]*(?:(?:includ\w+|incl\.?|inclusive\s+of|with|plus)\s+(?:(?:the|its|a)\s+)?(?:[\w-]+\s+){0,2}?(?:trucks?|lorr(?:y|ies)|"
                              r"trailers?|prime\s+movers?|tractors?|chassis|"
                              r"vehicles?)(?![A-Za-z])|(?:含|连同?|包括)[^，,。；;]{0,6}?(?:拖车|车头|牵引车|挂车|车辆|货车|卡车|板车|底盘))", re.I)
_WITHOUT_RE = re.compile(r"(?<![A-Za-z])(?:exclud\w+|excl\.?|exclusive\s+of|without|not\s+(?:including|counting))(?![A-Za-z])[^,;.()]{0,60}|(?:不含|不包括|不计|扣除|"
                         r"除去)[^，,。；;]{0,16}", re.I)
# the slings and the spreader beam count towards the limit: "including the lifting gear", "含吊具"
_GEAR = r"(?:(?:lifting|hoisting)\s+(?:gear|tackle|equipment|accessor\w+|beams?|frames?|devices?|attachments?)|slings?|spreaders?|rigging|shackles?|吊索具|吊具|索具|吊索|吊梁|吊带|钢丝绳)"
_GEAR_IN_RE = re.compile(r"(?:(?<![A-Za-z])(?:includ\w+|incl\.?|inclusive\s+of|with|plus|and)(?![A-Za-z])|[+&(（]|含|连|包括|及|和|与|加)[^;.。；]{0,80}?" + _GEAR, re.I)


def _other_goods(text: str) -> Optional[bool]:
    """True: the text speaks of accessories and of no panel; False: it names the panels; None: it names no goods."""
    clean = _TAKEN_ALONG_RE.sub(" ", text)
    return False if _PANEL_GOODS_RE.search(clean) else True if _OTHER_GOODS_RE.search(clean) else None


#: "maximum weight of a glass unit 180 kg", "双层玻璃单片不超过 180 kg": the glazier's limit for the pane, not for the panel around it
_PANE_RE = re.compile(r"(?<![A-Za-z])(?:glass|glazed|glazing|insulat(?:ed|ing)(?:\s+glass)?)\s+(?:units?|panes?|lites?|lights?)(?![A-Za-z])|(?<![A-Za-z])(?:IGUs?|DGUs?)(?![A-Za-z])|"
                      r"玻璃(?:单片|单块|单件|单元片|片|板片)|(?:每|单)[片块]玻璃", re.I)


def _not_the_panels(sentence: str, nouns: Sequence[str], about: str) -> bool:
    """Whether a limit per lift is the one of a machine that hangs or cleans the façade, and not of what brings the panels in. ``about``: the
    headings it stands under ("8 Installation"). A sentence about stillages or about unloading is about the panels that come in."""
    if _PANE_RE.search(sentence) and all(_noun(n) in _ONE_PANEL for n in nouns) and not _CARRIER_RE.search(sentence):
        return True
    if not any(_noun(n) in ("lift", "unit", "item", "piece") for n in nouns):
        return False                    # "each frame ... 1.5 tons as the passenger hoist is rated at 2 tons": the frame's own limit
    if _UPKEEP_RE.search(sentence):
        return True
    if _CARRIER_RE.search(sentence) or _UNLOADS_RE.search(sentence):
        return False
    return bool(_INSTALLER_RE.search(sentence) or (_noun(nouns[0]) == "lift" and _INSTALL_HEAD_RE.search(about) and not _LOGISTICS_HEADING_RE.search(about)))


@lru_cache(maxsize=64)
def _types_said(text: str) -> frozenset:
    """The container types and sizes a text names and does not refuse: "40HQ containers shall not exceed 26 t" -> {"40HQ"}."""
    if not re.search(r"20|40|45|柜|cube|top|rack|二十|四十", text):
        return frozenset()
    said = _container_types(text)
    return frozenset({*said["allowed"], *said["sizes"], *said["by_leave"], *said["unclear"]} - (set(said["refused"]) - set(said["unclear"])))


def _mass_limits(body: str, context: str = "", in_chapter: bool = False, lead: str = "", about: str = "") -> Dict[str, Any]:
    """The mass limits a clause sets, sorted by what they limit. A limit on a stillage, a crate, a piece or a crane
    lift is a per-package limit and a truck's is a vehicle limit: neither is ever compared with a container's gross
    mass. A figure in a sentence that reads like a transport limit but names none of these is returned as not placed,
    for a person - it never disappears. So does a sentence too dense to read figure by figure ("dense": its figure
    count and length; MAX_FIGURES_PER_SENTENCE, MAX_SENTENCE_CHARS), and one that lifts a limit ("may be raised to 26 t
    only in writing"). A figure is a limit by a limit word of its own (_governed): a floor load per m2, the mass of an empty
    stillage and the rating of a lashing ring are none. ``left``: sentences with a figure no kind took, outside a transport
    context. ``lead``: the line above an item ("Mass limits:"), whose words belong to the item. ``about``: the heading right above.
    ``for``: the container types a limit is said of ("20GP containers ... 12 t"); ``gear``: a lift limit counts the slings."""
    out: Dict[str, Any] = {"container": [], "basis": [], "written": {}, "package": [], "package_subjects": [], "vehicle": [],
                           "unplaced": [], "implausible": [], "pending": [], "dense": [], "left": [], "structural": False, "for": set(), "gear": False}
    goods, held = _other_goods(about) if about else None, set()     # "Fixings are packed in boxes. Each box shall not exceed 50 kg."
    other = goods or _OTHER_GOODS_RE.search(body) or (lead and _OTHER_GOODS_RE.search(lead))
    # the clause as a whole is about transport or packing ("Containers: 40HQ only. ... the terminal accepts up to 32 t")
    clause_transport = bool(_TRANSPORT_RE.search(_STRUCTURAL_LOAD_RE.sub(" ", body)) or _names_container(body)
                            or (context and _TRANSPORT_RE.search(context)) or (lead and (_TRANSPORT_RE.search(lead) or _names_container(lead))))
    carried = (False, False)
    for sentence in (s.strip() for s in _SENTENCE_RE.split(body) if s and s.strip()):
        _checkpoint()
        above = 0
        if lead:
            above = len(lead) + 1               # (a figure of the line above belongs to that line)
            sentence, lead = f"{lead} {sentence}", ""
        plain = _STRUCTURAL_LOAD_RE.sub(_spaces, sentence)
        figures = _mass_figures(plain)
        said = _COUNTED_RE.sub(_spaces, plain) if figures else plain
        # "Maximum weight per container: 26 t; per crate: 2 t": a bare figure after a semicolon keeps the limit before it
        before = carried
        limit, massy = bool(_LIMIT_RE.search(said)) or before[0], bool(_MASS_WORD_RE.search(plain)) or before[1]
        carried = (limit, massy) if sentence.endswith((";", "；")) else (False, False)
        own_goods = _other_goods(plain) if other else None
        if other:
            holders = {_noun(m.group(0)) for m in _CARRIER_RE.finditer(plain)}
            if own_goods is not None or (goods and (holders & {"stillage", "A-frame", "frame", "rack"} or (held and holders - held))):
                goods = bool(own_goods)         # (a stillage, or a holder the sentence about the accessories did not name, is the panels' again)
            held |= holders
        if not figures and limit and massy and any(_spelt(m) is None for m in _WORD_MASS_RE.finditer(plain)):
            out["unplaced"].append(sentence)    # "one (10) tonnes": which of the two?
        if not figures or figures[-1][1] < above:
            continue
        dense = len(figures) > MAX_FIGURES_PER_SENTENCE or len(sentence) > MAX_SENTENCE_CHARS
        rules = [] if dense else [_governed(said, start, end, before[0]) for _, start, end in figures]
        limit = limit or any(rules)
        # "Each 40HQ shall not exceed 26 t": a container type code is a container term too
        # ... and under a packing / transport heading a limit needs no transport word of its own ("4.3.2 每件不得超过2吨")
        transport = bool(clause_transport or _TRANSPORT_RE.search(plain) or _names_container(plain) or (limit and (in_chapter or _CARRIER_RE.search(plain))))
        if dense:
            # only a sentence whose figures could be read as a limit (placed or not placed below) goes to a person
            if (limit and (massy or transport)) or (transport and massy):
                out["dense"].append((len(figures), len(sentence)))
            continue
        # the sentence's subject kinds, found once: every figure looks them up instead of re-scanning the sentence
        kinds = _subject_kinds(_SUBJECT_RE.finditer(plain))
        if limit and (transport or (massy and kinds - {"other"})) and (
                not _upper_bound(plain) or _lifted(plain) or (len(figures) > 1 and _RESPECTIVELY_RE.search(plain))):
            # Lower/mixed bounds are not maximum masses, and an exception is no limit. Preserve the exact
            # sentence for human review rather than manufacturing an upper limit. ("单轨吊额定起重量不小于1吨" is a minimum)
            out["unplaced"].append(sentence)
            continue
        clean = _understood(plain)
        turned = bool(_NEG_RE.search(clean))
        elsewhere = _other_use(plain)
        left = structural = False
        since = 0
        implausible_before = len(out["implausible"])
        for (kg, start, end), rule in zip(figures, rules):
            if start < above:
                since = end if rule else since
                continue
            cut, own = _own_part(clean, start)
            if plain != sentence and _STRUCTURAL_LOAD_RE.search(sentence, cut, start):
                left = structural = True                # "the dead load of each panel shall not exceed 600 kg"
                continue
            if rule and turned:
                # a "not" of the figure's own part that the reader does not know: "containers below 10 t shall not use the ramp"
                following = _BREAK_RE.search(clean, end)
                rule = not (_NEG_RE.search(own) or _NEG_RE.search(clean, end, following.start() if following else len(clean)))
            if not rule or elsewhere or _PER_MEASURE_RE.match(plain, end) or _MEASURE_BEFORE_RE.search(plain, cut, start) \
                    or _no_limit_of_one(plain, cut, start, end, since):
                left = True
                continue
            subject, nouns = _subject(plain, start, end, kinds, since) if massy or transport else (None, ())
            earlier, since = since, end
            if subject == "container" and "vehicle" in kinds and (
                    _WITH_VEHICLE_RE.search(_WITHOUT_RE.sub(" ", plain[max(earlier, start - _LOOK_BACK):start])) or _THEN_VEHICLE_RE.match(plain, end)):
                subject = "vehicle"                     # "the container including prime mover and trailer": 38 t is the road's limit
            types = _types_said(plain) or _types_said(about) or _types_said(context) if subject == "container" else set()
            if (subject == "package" and (goods or _not_the_panels(plain, nouns, about))) or (subject == "container" and own_goods and not types):
                out["unplaced"].append(sentence)        # a pallet of sealant, a gondola: a limit, and not the panels'
                continue
            if subject == "container" and not _CONTAINER_KG[0] <= kg <= _CONTAINER_KG[1]:
                # "shall not exceed 20.000 kg" (a European thousands point) is 20 kg, and no container is limited to 20 kg
                # or to 60 t: a figure outside what a container can weigh is never compared on its own. Beside a
                # plausible limit of the same clause it is one more figure (several figures: a person reads the clause);
                # alone, the sentence goes to a person (see logistics_clauses)
                out["implausible"].append(kg)
                continue
            if subject == "container":
                out["container"].append(kg)
                out["for"] |= types
                out["basis"].append(_basis(plain, end, clean))
                written = _written(plain, start, end)
                if written:
                    out["written"][kg] = written
            elif subject == "package":
                out["gear"] = out["gear"] or bool(_GEAR_IN_RE.search(_WITHOUT_RE.sub(" ", plain)))
                for noun in nouns or ("package",):
                    out["package"].append(kg)
                    out["package_subjects"].append(noun)            # "Tower crane | 2.5 tonnes per stillage" is the stillage's
            elif subject == "vehicle":
                out["vehicle"].append(kg)
            else:
                left = True
        out["structural"] = out["structural"] or structural
        # a figure no kind took, in a sentence that reads like a transport limit, goes to a person - even when another
        # figure of the same sentence was placed ("20 t per container and 9,000 lbs per ...")
        if left and transport and (limit or massy) and not structural:
            out["unplaced"].append(sentence)
        elif left and limit and massy and _UPKEEP_RE.search(plain):
            out["unplaced"].append(sentence)            # "擦窗机额定载重250公斤": a number a person sees, though it is not the panels'
        elif left:
            out["left"].append(sentence)
        elif implausible_before != len(out["implausible"]) and not out["container"]:
            out["pending"].append(sentence)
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


_NOT_ONLY_RE = re.compile(r"(?i)(?<![A-Za-z])not\s+(?:only|just|merely)(?![A-Za-z])")


def _refuses(sentence: str) -> Optional["re.Match[str]"]:
    """The word that turns the sentence round, or None. The "not" of a mass limit ("the payload of each 40HQ shall not
    exceed 22 t") refuses no type."""
    from packing_assistant.tools.tender_parse import _REFUSE_RE

    return _REFUSE_RE.search(sentence) and _REFUSE_RE.search(_NOT_ONLY_RE.sub(_spaces, _LIMIT_NOT_RE.sub(_spaces, sentence)))


# the parts of a sentence about container types; the refusal belongs to the types of its own part: "采用40HQ，不得使用开顶柜",
# "40-foot containers can enter, but 45-foot containers are too long for the gate". A Chinese list (A、B) is one part
_TYPE_PART_RE = re.compile(r"\s*[,，；;|]\s*|\s*[(（](?=\s*(?:(?:not|no|never|except)(?![A-Za-z])|不|禁|勿|严禁))|(?<![A-Za-z])(?P<but>but|while|whereas|"
                           r"however|although|though)(?![A-Za-z])|(?P<cn>但是?|然而)", re.I)
# "shall not, under any circumstances, use", "shall, in no case, be used": the words between the commas cut nothing apart
_INSERTED_RE = re.compile(r"((?<![A-Za-z])(?:shall|must|should|will|may|might|can|cannot|is|are|be|do|does|not|never)\s*),([^,，;；|]{1,80}),", re.I)
_VERB_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|should|will|may|might|can|cannot|is|are|be|to|only|us(?:e|ed|ing)|accept\w*|allow\w*|permit\w*|requir\w+|"
                      r"ship\w*|deliver\w*|pack\w*|suppl\w+|provid\w+|receiv\w+|tak(?:e|es|ing))(?![A-Za-z])|[:：]|应|须|可|用|采|使|为|是|接受|允许|装|运|选|宜|得|能|仅|"
                      r"只|限|全部|一律", re.I)
# ... a verb that makes a sentence of its own: "open-top containers used for scrap" and "the use of open-top" may be items of a list
_MAIN_VERB_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|should|will|may|might|can|cannot|is|are|only|to\s+be|accepts|allows|permits|requires|takes|receives|"
                           r"uses|prefers|we\s+\w+)(?![A-Za-z])|[:：]|"
                           r"^\s*(?:(?:and|so|then|instead|please)\s+)*(?:use|ship|pack|deliver|supply|provide)\s|"
                           r"(?<![A-Za-z])(?:accepted|acceptable|allowed|permitted|required|preferred|mandatory|yes)\s*$|应|须|可|用|采|使|为|是|选|宜|得|能|仅|只|限|全部|一律", re.I)
_ONLY_RE = re.compile(r"(?<![A-Za-z])only(?![A-Za-z])|仅|只|全部|一律", re.I)
# "are not accepted", "不得使用" refuse; "shall not be stacked" only says something else of the containers it names
_TAKES_RE = re.compile(r"(?<![A-Za-z])(?:accept\w*|allow\w*|permit\w*|us(?:e|ed|ing)|suitabl\w*|admit\w*|receiv\w*|tak(?:e|es|en|ing)|enter\w*|"
                       r"pass\w*|access\w*|fit\w*|approv\w*|offer\w*|consider\w*|employ\w*|turn(?=\s+(?:in|into|at|round|around|within|on|here)(?![A-Za-z]))|"
                       r"negotiate|man(?:oeuv|euv)\w*|reach|"
                       r"(?:get|drive|go)\s+(?:in|into|through|to|round|past)|brought\s+(?:in|into|to|onto))(?![A-Za-z])|"
                       r"接受|使用|采用|选用|允许|进入|进场|入场|通过|通行|驶入|开进|转弯|掉头|到达|适用|适合|考虑", re.I)
# a refusing part that names no type may refuse a thing of its own: behind the refusal ("shall not use soft tops", "no LCL",
# "不接受拼箱") or before it ("LCL shipments will not be accepted"). "which cannot be accepted", "不得进入工地" have none
_REFUSES_NEXT_RE = re.compile(
    r"(?:(?:not|never|cannot|nor|n['’]t)\s+(?:\w+ly\s+)?(?:accept|allow|permit|use|admit|receive|take|offer|consider|employ)|no|neither|none\s+of|without|"
    r"avoid\w*|rejects?|refuses?|prohibits?|forbids?|bans?|exclud(?:es?|ing))(?![A-Za-z])|"
    r"(?:不(?:得|应|宜|可|能|准|许|允许|予|再)?|禁止|严禁|勿|无法|谢绝|避免)(?:接受|接收|使用|采用|选用|允许|考虑)|(?:禁止|禁(?!止)|严禁|谢绝|避免|拒收|拒绝|拒(?![收绝]))(?![进驶入通])", re.I)
_NO_NOUN_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|should|will|may|can|could|would|do|does|is|are|be|been|and|or|so|but|therefore|hence|thus|also|"
                         r"then|which|that|they|these|those|it|this|such|the|a|an|any|all|both|each|their|its|use|usage|of|types?|sizes?|latter|former|however|"
                         r"owing|due|to|as|because|since|for|normally|generally|strictly|(?:sub|main\s+)?contractors?|suppliers?|we|containers?|"
                         r"box(?:es)?)(?![A-Za-z])|"
                         r"集装箱|货柜|柜型|箱型|柜子?|接受|接收|使用|采用|选用|允许|考虑|进入|进场|入场|通过|通行|驶入|适用|适合|得|能|可|宜|应|准|许|予|以|也|亦|均|都|一律|再|收|此类|该类|这类|"
                         r"上述|以上|此|该|其|等|分包商|供应商|总包|承包商|工地|现场|大门|码头|场地|本|项目|工程|[\s\W]", re.I)


def _refused_thing(part: str, no: "re.Match[str]") -> str:
    """Where a refusing part that names no type has a thing of its own: "after" the refusal, "before" it, "verb" - it only says
    what shall not be done ("must not be damaged") -, or "": the refusal is about what the part does not name."""
    active = _REFUSES_NEXT_RE.match(part, no.start())
    if not active and no.group(0).isascii() and not _VERB_RE.search(part):
        active = no                     # "not soft tops", "never in soft-sided"
    rest = len(_NO_NOUN_RE.sub("", part[(active or no).end():])) >= 2
    if active and rest:
        return "after"
    if len(_NO_NOUN_RE.sub("", part[:no.start()])) >= 2:
        return "before"
    return "verb" if rest and not _TAKES_RE.search(part) else ""


_PLAIN_NOT_RE = re.compile(r"(?i)not|no|none|never|cannot|neither|nor|n['’]t|不|禁|勿|无法")
_ASIDE_RE = re.compile(r"(?<![A-Za-z])(?:stack\w*|laid|lying|flat(?![\s-]*racks?)|upright|lash\w*|opened|seal\w*|mix\w*|overload\w*|parked)(?![A-Za-z])|"
                       r"叠|堆|平放|竖|绑扎|混装|超载|停放", re.I)
_ELSE_RE = re.compile(r"(?:时|则|的|情况下?)[^，,。；;]{0,4}?(?:可|应|须|宜|改)")
_OTHER_TYPES_RE = re.compile(r"(?<![A-Za-z])(?:other|others|else|alternative)(?![A-Za-z])|其他|其它|其余|别的|另外", re.I)
# "all types except 40HQ" refuses what follows it; "20GP instead of 40HQ" leaves open whether 40HQ is refused
_EXCEPT_TYPE_RE = re.compile(r"(?<![A-Za-z])(?:except(?:ing)?|with\s+the\s+exception\s+of|other\s+than|apart\s+from|unless|save\s+for)(?![A-Za-z])|"
                             r"除(?=[^，,。；;]{1,20}外)", re.I)
_INSTEAD_RE = re.compile(r"(?<![A-Za-z])(?:instead\s+of|rather\s+than|in\s+(?:lieu|place)\s+of|replac\w+)(?![A-Za-z])|代替|替代|替换|而非|而不是|改为|改用|(?:HQ|GP|"
                         r"HC|柜|箱)\s*(?:以|之)外", re.I)
# what a sentence may say of a type it lets in: any duty ("shall be insured", "must be numbered": they are used), and with "is", "will"
# or "can" the words below ("are preferred", "can enter by Gate 2"). Other words there ("are out of the question", "will be returned
# unopened") are nothing the program knows: it offers no type by them
_OF_TYPE_RE = re.compile(r"(?i)(?<![A-Za-z])(?:shall|must|should|will|would|may|might|can|could|is|are|was|were|has|have|had|need)(?![A-Za-z])")
_NOT_OF_TYPE_RE = re.compile(r"(?i)(?<![A-Za-z])(?:in|into|inside|within|by|with|per|on|onto|via|from|for|to)\s+"
                             r"(?:(?:the|an?|each|every|any|all|one|two|three|\d+|x|nos?\.?|of|loaded|empty|new|standard|dry|sealed|full|such|these|those)\s+){0,4}"
                             r"(?:20|40|45|open|flat|high)")
_KNOWN_OF_TYPE_RE = re.compile(
    r"(?i)\s*(?:shall|must|should|(?:is|are|has|have|need)\s+to)\s+[a-z]|\s*(?:(?:shall|must|should|will|would|may|might|can|could|is|are|be|been|"
    r"being|has|have|need|to|only|always|all|both|each|then|also|again|"
    r"now|instead|well|very|"
    r"(?!only)\w+ly)\s+){0,8}(?:us|ship|transport|deliver|pack|load|unload|offload|lift|suppl|provid|stuff|unstuff|devan|stow|seal|weigh|inspect|fumigat|clean|"
    r"label|mark|fit|equip|"
    r"clos|open|kept|check|verif|insur|number|photograph|escort|remov|collect|lin(?:ed|ing)|driven|track|protect|regist|expect|plan|propos|foreseen|schedul|"
    r"ventilat|offer|return\w*\s+(?:empty|to\s)|position|plac|park|stack|secur|lash|handl|mov|brought|carr|receiv|accept|allow|permit|admit|approv|"
    r"prefer|requir|need|necess|consider|suitab|availab|"
    r"mandator|compulsor|standard|possib|feasib|assum|adopt|select|chos|specif|agree|book|arrang|hir|dry|new|sound|water|weather|wind|undamag|free|in\s|of\s|on\s|"
    r"at\s|by\s|with\s|as\s|not|no\s|more|less|max|limit|restrict|enter|pass|reach|access|arriv|leav|hold|contain|take|have|exceed|compl|conform|meet|bear|stay|"
    r"remain|stand|come|go\s|accord|subject|due|up\s|below|under|full|empty|loaded|fine|ok|welcome|(?:the|an?)\s+(?:\w+\s+){0,2}(?:standard|preferred|"
    r"required|must|type|option|requirement|rule|norm|choice)|\d|HQ|GP|general|high|open|flat|[^A-Za-z\s]|$)")
# ... and words of trouble beside a type: "we advise against", "fail the clearance check", 难以进场
_WARY_RE = re.compile(r"(?<![A-Za-z])(?:(?:stay|remain|keep|kept)\s+(?:off|out|outside|away|clear)|hazard\w*|danger\w*|problem\w*|difficult\w*|"
                      r"fail(?:s|ed)?|frown\w*|object(?:s|ed)?\s+to|rul(?:e|es|ing)\s+out|"
                      r"restrictions?(?!\s+to)|against\s+(?:(?:the\s+)?us(?:e|ing)\s+(?:of\s+)?)?(?=20|40|45|open|flat|high))(?![A-Za-z])|难以|暂停|困难|危险|风险", re.I)
# "no 20GP, 40GP or open tops shall be used", "under no circumstances, ...": a "no" whose verb stands in a later part
_NO_OF_A_LIST_RE = re.compile(r"(?i)no|neither|none")
_AVOID_RE = re.compile(r"(?i)(?<![A-Za-z])avoid(?:s|ing)?(?![A-Za-z])")
_LIST_WORD_RE = re.compile(r"(?i)(?<![A-Za-z])(?:or|nor|and|as\s+well\s+as)(?![A-Za-z])")


def _type_parts(sentence: str, named_in: Any) -> List[Tuple[str, str]]:
    """The parts of a sentence: (what stands before it - "but" or a mark -, its words). "and" ends a part only between two
    types with a verb each. An insertion ("will, at this gate, block the road") is left out, unless it turns the sentence."""
    def joined(m: "re.Match[str]") -> str:
        said = m.group(2)
        return f"{m.group(1)} {said if _refuses(said) or _EXCEPT_TYPE_RE.search(said) or named_in(said) else ''} "

    parts, at, before = [], 0, ""
    sentence = _INSERTED_RE.sub(joined, sentence)
    for m in _TYPE_PART_RE.finditer(sentence):
        parts.append((before, sentence[at:m.start()]))
        at, before = m.end(), "but" if m.group("but") or m.group("cn") else m.group(0).strip()
    parts.append((before, sentence[at:]))
    out: List[Tuple[str, str]] = []
    for but, part in parts:
        for m in list(re.finditer(r"(?i)\s+and\s+", part))[:4]:
            if all(_VERB_RE.search(side) and named_in(side) for side in (part[:m.start()], part[m.end():])):
                out.append((but, part[:m.start()]))
                but, part = "and", part[m.end():]
                break
        out.append((but, part))
    return [(but, part) for but, part in out if part.strip()]


def _unknown_said(parts: Sequence[Tuple[str, str]], named_in: Any) -> set:
    """The types of which a part says something the program does not know ("... are out of the question"): they are no offer."""
    unknown: set = set()
    waiting: set = set()                        # "the use of 20GP containers, although cheaper, is ruled out": the verb comes later
    for mark, part in parts:
        verb, named = _OF_TYPE_RE.search(part), named_in(part)
        if named and _WARY_RE.search(part):
            unknown |= named
        if verb and waiting and not named and re.fullmatch(r"(?i)\s*(?:(?:which|that|and|these|they)\s+)?", part[:verb.start()]):
            unknown |= waiting if not _KNOWN_OF_TYPE_RE.match(part, verb.start()) else set()
        if verb and named and not _KNOWN_OF_TYPE_RE.match(part, verb.start()) and not _NOT_OF_TYPE_RE.search(part, 0, verb.start()):
            unknown |= named_in(part[:verb.start()]) | (waiting if mark != "but" else set())
        waiting = named if named and not verb and mark != "but" and not _NOT_OF_TYPE_RE.search(part) else set() if verb or named else waiting
    return unknown


def _read_parts(parts: Sequence[Tuple[str, str]], named_in: Any) -> Optional[List[Dict[str, Any]]]:
    """How each part of a sentence speaks of the types it names (``how``): "yes" - it has a verb and refuses nothing; "bare" - it has
    none; "no" - it refuses them (``verdict``); "list" - it refuses a thing the reader does not know, and a list may go on from it;
    "aside" - it says "not" of something else ("and shall not be laid flat"). ``where``: whether what it refuses stands "before" or
    "after" the refusal. ``open``: a "no" whose verb stands in a later part. None: the parts cannot be told apart."""
    read: List[Dict[str, Any]] = []
    for mark, part in parts:
        named, no, but_for = named_in(part), _refuses(part) or _AVOID_RE.search(part), _EXCEPT_TYPE_RE.search(part)
        item: Dict[str, Any] = {"mark": mark, "part": part, "named": named, "how": "yes" if _MAIN_VERB_RE.search(part) else "bare",
                                "verdict": "", "where": "", "open": False, "except": set()}
        read.append(item)
        if not no:
            if but_for:                                     # "all types except open tops"; "除尾货外均用40HQ" leaves out what stands before 外
                left_out = part[but_for.end():]
                item["how"], item["except"] = "yes", named_in(left_out.split("外", 1)[0] if but_for.group(0) == "除" else left_out)
            continue
        aside = _ASIDE_RE.search(part)
        firm = not aside and (not _PLAIN_NOT_RE.fullmatch(no.group(0)) or bool(_TAKES_RE.search(part)))
        item["open"] = bool(not aside and _NO_OF_A_LIST_RE.fullmatch(no.group(0)) and not _VERB_RE.search(part))
        if named:
            first, then = named_in(part[:no.start()]), named_in(part[no.end():])
            unsure = but_for or (first and then) or (then and _ELSE_RE.search(part, no.end()))       # "条件不允许时可采用40GP"
            item.update(how="no", where="before" if first else "after", verdict="doubt" if unsure else "no" if firm else "aside")
            continue
        if aside:
            item["how"] = "aside"
            continue
        if _OTHER_TYPES_RE.search(part):                    # "不接受其他柜型" refuses no type that is named; "or any other type" ends a list
            item["where"] = "before" if _LIST_WORD_RE.match(part.strip()) else "verb"
        else:
            item["where"] = _refused_thing(part, no)
            if not item["where"] and not but_for and any(r["named"] for r in read[:-1]):
                for earlier in read[:-1]:                   # "45HQ集装箱超出转弯半径，不能进场，请用40HQ": it is about what stands before
                    earlier["verdict"] = "doubt"
                item.update(how="list", where="before")
                continue
            if not item["where"] or (firm and item["where"] == "verb"):
                return None                                 # refused, but what? "..., which cannot be accepted"
        if but_for and not item["open"]:
            return None
        item["how"] = "list" if item["where"] != "verb" or item["open"] else "aside"
    return read


def _sides(sentence: str, named_in: Any) -> Tuple[set, set, set, set]:
    """(offered, refused, in doubt, only mentioned) of the types in a sentence that also refuses something. A type is offered
    only by a part with a verb of its own, or by one no refusal can reach. A list shares its refusal ("no soft tops, open tops or
    flat racks shall be used", "20GP, LCL and breakbulk will not be accepted"); where it may be a list or not ("不接受拼箱，40HQ整柜")
    the types are in doubt, and where the parts cannot be told apart ("40HQ containers, owing to the gate, cannot be accepted")
    all types of the sentence are: a person reads it. Mentioned: a "not" about something else ("40HQ containers shall not be stacked")."""
    every = named_in(sentence)
    parts = _type_parts(_SURE_LIFT_RE.sub(_spaces, sentence), named_in)             # "unless otherwise agreed" refuses nothing
    read = None if _INSTEAD_RE.search(sentence) else _read_parts(parts, named_in)
    if read is None:
        return set(), set(), every, set()
    # what stands before and behind a part that names types without a verb of its own; a "but" ends every reach
    behind: Optional[Dict[str, Any]] = None
    for item in read:
        behind = None if item["mark"] == "but" else behind
        item["behind"] = behind
        if item["how"] in ("no", "list", "yes"):
            behind = item
    ahead: Optional[Dict[str, Any]] = None
    listed = False                              # whether "or" / "and" ends the list this part may stand in (a "，" ends no list surely)
    for item in reversed(read):
        listed = item["mark"] != "，" and (bool(_LIST_WORD_RE.search(item["part"])) or (listed and item["how"] == "bare"))
        item["ahead"], item["listed"] = ahead, listed
        ahead = item if item["how"] in ("no", "list", "yes") else ahead
        if item["mark"] == "but":
            ahead, listed = None, False

    def takes(item: Optional[Dict[str, Any]]) -> bool:      # "... shall be used", and not "... shall be stacked"
        return bool(item and item["how"] == "yes" and _TAKES_RE.search(item["part"]) and not _ASIDE_RE.search(item["part"]))

    sides: Dict[str, set] = {"yes": set(), "no": set(), "doubt": set(), "aside": set()}
    for item in read:
        named, how, before, after = item["named"], item["how"], item["behind"], item["ahead"]
        verdict = item["verdict"] or "yes"
        reached = bool(before and before["how"] in ("no", "list"))
        if item["verdict"] == "doubt":
            pass
        elif how == "no" and item["open"] and takes(after):
            verdict = "no"                      # "no 20GP, 40GP or open tops shall be used"
        elif how == "yes" and reached and not _ONLY_RE.search(item["part"]):
            if before["open"]:                  # ... whose verb stands here
                verdict = "no" if item["listed"] and takes(item) and not item["except"] else "doubt"
            elif item["except"] or re.match(r"(?i)\s*(?:or|nor)\s|\s*或", item["part"]):
                verdict = "doubt"
        elif how == "bare" and reached:         # "shall not use soft tops, open tops or flat racks"; "LCL will not be accepted, 40HQ"
            verdict = "no" if before["where"] == "after" and item["listed"] and before["verdict"] != "doubt" else "doubt"
        elif how == "bare" and after and after["how"] in ("no", "list") and after["where"] == "before":
            verdict = "no" if before is None and item["listed"] else "doubt"
        if verdict == "yes":
            sides["no"] |= item["except"]
            named = named - item["except"]
        sides[verdict] |= named
    unknown = sides["yes"] & _unknown_said(parts, named_in)
    sides["yes"] -= unknown
    sides["aside"] |= unknown
    if sides["yes"] & sides["no"] or every - set().union(*sides.values()):          # said both ways, or a size whose list was cut apart
        return set(), set(), every, set()
    return sides["yes"], sides["no"], sides["doubt"], sides["aside"]


# why a type is asked for or refused is no word about the type: "Only 20 ft containers can be used because the access road is not wide enough for
# longer trailers", "因隧道限高，..." - but "because a 40 ft container does not fit through the gate" refuses the 40 ft
_REASON_RE = re.compile(r"[,;]?\s*(?:(?<![A-Za-z])(?:because|since|due\s+to|owing\s+to|in\s+view\s+of|given\s+that|for\s+the\s+reason|as(?=\s+(?:the|an?|our|its|it|"
                        r"there|no|these|those|this|\d)(?![A-Za-z])))"
                        r"(?![A-Za-z])|:(?=\s+(?:the|an?|our|it|there|no)\s)|\s[–—-]\s(?=(?:the|an?|our|it|there|no)\s))", re.I)
_REASON_FIRST_RE = re.compile(r"\s*(?:\d[\d.]*\s*)?(?:(?:because|since|as|due\s+to|owing\s+to|in\s+view\s+of|given)(?![A-Za-z])[^,;.]{1,120},|(?:因为?|由于|鉴于|"
                              r"考虑到)[^，,。；;]{1,60}[，,])", re.I)
# a "not" that holds for some hours only refuses no type: "40HQ containers will not be allowed to enter the site before 9 am"
_FOR_SOME_HOURS_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:before|after|until|between|from|during|outside|earlier\s+than|later\s+than)\s+(?:\d{1,2}(?:[.:]\d\d)?\s*(?:am|pm|a\.m|p\.m|hrs?|hours|noon)|"
    r"\d{1,2}:\d\d|\d{4}\s*(?:hrs?|h)|noon|"
    r"midnight|(?:the\s+)?(?:\w+\s+){0,2}(?:peak|rush|school|night|working|normal|office)[\s-]+(?:hours?|times?|period|run))|on\s+(?:any\s+)?(?:(?:mon|tues|wednes|"
    r"thurs|fri|satur|sun)days?|public\s+"
    r"holidays?|weekends?)|at\s+night|overnight|for\s+(?:more|longer)\s+than\s+\w+\s+(?:hours?|days?|minutes?))(?![A-Za-z])|"
    r"\d{1,2}\s*(?:[:：]\s*\d\d|[点时])|夜间|高峰|白天|周末|节假日|(?:周|星期)[一二三四五六日天]|过夜", re.I)
# "Any container other than 40HQ needs the written consent of ...", "除40HQ外，其他柜型不得使用": the type that is left out is the one asked for
_OTHER_THAN_RE = re.compile(r"(?<![A-Za-z])(?:(?:any|no|all|other)\s+(?:[\w-]+\s+){0,3}?)?(?:containers?|types?|sizes?)\s+(?:(?:types?|sizes?)\s+)?(?:other\s+than|"
                            r"except(?:ing)?(?:\s+for)?|apart\s+from|"
                            r"different\s+from|differing\s+from)\s+(?P<type>[^,.;]{2,30})|"
                            r"除(?:了)?(?P<cn>[^，,。；;]{2,14}?)(?:以|之)?外[，,]?[^，,。；;]{0,6}?(?:其他|其它|其余|任何|所有)|(?P<cn2>[^，,。；;]{2,14}?)(?:以|之)外的(?:其他|其它)?(?:柜|集装箱|箱)", re.I)
_LEAVE_WORD_RE = re.compile(r"(?<![A-Za-z])(?:consent|approval|permission|approved)(?![A-Za-z])|批准|同意|许可|认可", re.I)
# a type without its size in Chinese: 高柜 is a high cube ("不允许使用高柜" refuses the 40HQ)
_CN_BARE_TYPE_RE = re.compile(r"(?P<high>超?高[柜箱])|平柜|普柜|标柜|干货柜|干柜")


_BARE_KINDS = {"HQ", "GP", "OT", "FR"}


def _type_sentences(sentence: str, named_in: Any) -> List[str]:
    """A sentence about container types without its reason; a reason that names a type itself is a sentence of its own."""
    first = _REASON_FIRST_RE.match(sentence)
    if first and named_in(sentence[first.end():]) and not named_in(first.group(0)):
        sentence = sentence[first.end():]
    for reason in _REASON_RE.finditer(sentence):
        said, why = sentence[:reason.start()], sentence[reason.end():]
        if named_in(said):
            if not _MAIN_VERB_RE.search(said):          # "40HQ containers, owing to the gate height, cannot be accepted": the verb comes later
                return [sentence]
            return [said, why] if named_in(why) else [said]
    return [sentence]


_TYPE_SENTENCE_RE = re.compile(r"(?<=[;。；])\s*|(?<=[.])(?<!etc\.)(?<!e\.g\.)(?<!i\.e\.)(?<!No\.)(?<!max\.)(?<!approx\.)(?<!incl\.)\s+")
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


def _container_types(body: str, lead: str = "") -> Dict[str, List[str]]:
    """What a clause says about container types (_types_of), as lists of its own. A clause that is one sentence is asked for twice: once for its
    types, once for whose limit it sets."""
    return {name: list(types) for name, types in _types_of(body.strip(), lead).items()}


@lru_cache(maxsize=64)
def _types_of(body: str, lead: str = "") -> Dict[str, List[str]]:
    """What a clause says about container types: allowed and sizes (a size without a type), refused, by_leave ("only with the
    prior written approval of ..." - not a type the tender offers), named (all it offers or leaves open) and unclear - the types
    of ``refused`` that stand in a sentence that says "not" of something the program cannot tell ("40HQ containers, which shall
    not be stacked"): no type to plan in before a person has read the clause. Offices, stores and bins are left out.
    ``lead``: the line above an item ("The following containers are not accepted:")."""
    from packing_assistant.tools.tender_parse import _CONTAINER_RE, _container_codes

    body = re.sub(r"(?i)(?<![\d.])(20|40|45)-(?=(?:ft|foot|feet)(?![A-Za-z]))", r"\1 ", body)         # "40-foot high cube" is a 40HQ
    # ... and so is "40 ft containers (high cube)", "40' containers, high cube type"
    body = re.sub(r"(?i)(?<![\d.])(20|40|45)\s*(ft\.?|foot|feet|['’′])\s*(containers?|box(?:es)?)\s*[(（,]\s*(high[\s-]*cubes?|HC|HQ)(?![A-Za-z])(?:\s+types?)?\s*[)）]?",
                  r"\1 \2 high cube \3", body)

    def named_in(part: str) -> set:
        named = _container_codes(part) | {f"{m.group(1)}GP" for m in _GP_RE.finditer(part)} | _sizes_in(part)
        if "柜" in part or "高箱" in part:
            named |= {"HQ" if m.group("high") else "GP" for m in _CN_BARE_TYPE_RE.finditer(_CONTAINER_RE.sub(_spaces, part))}
        return named

    offered, refused, doubt, aside, by_leave = set(), set(), set(), set(), set()
    whole = named_in(body)
    if whole:
        turned = bool(lead and (_refuses(lead) or _EXCEPT_TYPE_RE.search(lead)))
        sentences = [p for s in _TYPE_SENTENCE_RE.split(_FT_DOT_RE.sub(r"\1", body)) if s for p in _type_sentences(s, named_in)]
        for sentence in sentences:
            named = named_in(sentence) if len(sentences) > 1 or len(sentence) < len(body) - 2 else whole
            if not named or _other_use(sentence):
                continue
            if _OTHER_GOODS_RE.search(sentence) and _other_goods(sentence):
                aside |= named                  # "20ft containers may be used for accessories and brackets": no offer for the panels
                continue
            than = None if turned else _OTHER_THAN_RE.search(sentence)
            left_out = named_in(next(g for g in (than.group("type"), than.group("cn"), than.group("cn2")) if g)) if than else set()
            if left_out and left_out == named and _LEAVE_WORD_RE.search(sentence) and not _INSTEAD_RE.search(sentence):
                offered |= named                # every other type is refused or needs leave
                continue
            if _FOR_SOME_HOURS_RE.search(sentence) and _refuses(sentence) and not turned and len(_type_parts(sentence, named_in)) == 1:
                aside |= named                  # it is the hours that are refused
                continue
            if _APPROVAL_RE.search(sentence) and _BY_LEAVE_RE.search(sentence) and (_refuses(sentence) or _APPROVAL_RE.search(_SURE_LIFT_RE.sub(" ", sentence))):
                # "Panels shall be delivered in 40HQ, and open-top containers may be used only with approval": the part
                # that speaks of approval, when it names a type itself; else the whole sentence. ("Unless otherwise approved,
                # only 40HQ containers may be used" offers the 40HQ without anybody's leave)
                parts = [p for p in re.split(r"[,，]\s*|(?<![A-Za-z])(?:but|while|whereas)(?![A-Za-z])", sentence)
                         if _APPROVAL_RE.search(p) or _BY_LEAVE_RE.search(p)]
                leave = (set().union(*(named_in(p) for p in parts)) if parts else set()) or named
                by_leave |= leave
                offered |= named - leave
            elif turned:
                doubt |= named                  # an item under "The following are not accepted:": a person reads both lines
            elif _refuses(sentence) or _EXCEPT_TYPE_RE.search(sentence) or _INSTEAD_RE.search(sentence):
                for known, more in zip((offered, refused, doubt, aside), _sides(sentence, named_in)):
                    known |= more
            else:
                unknown = _unknown_said(_type_parts(sentence, named_in), named_in) if _OF_TYPE_RE.search(sentence) or _WARY_RE.search(sentence) else set()
                offered |= named - unknown
                aside |= unknown
    # what another sentence offers stays offered beside "40HQ containers shall not be stacked", but not beside a refusal
    offered -= refused | doubt | by_leave
    refused -= by_leave
    unclear = (doubt | aside) - offered - refused - by_leave
    offered -= {kind for kind in _BARE_KINDS & offered if any(n != kind and n.endswith(kind) for n in offered)}      # "40尺高柜 ... 每个高柜"
    codes = {n for n in offered if not n.endswith(" ft")}
    turned_down = refused | unclear
    return {"named": sorted(codes | (unclear if offered else turned_down)), "refused": sorted(turned_down), "allowed": sorted(codes),
            "sizes": sorted(offered - codes), "by_leave": sorted(by_leave), "unclear": sorted(unclear)}


_STRETCH_CUT_RE = re.compile(r"[,，;；、]|(?<![A-Za-z])(?:and|but|while|whereas)(?![A-Za-z])|并且?|而且?|但是?|且", re.I)
_MODAL_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|should|may|might|can|cannot|will|is|are|need|do|does|to|avoid\w*|keep|ensure)(?![A-Za-z])|应|须|不|得|"
                       r"可|要|宜|能|需|采|用|勿|禁|避免", re.I)
# a word that turns what is said of a handling term, in whatever way
_TURN_RE = re.compile(_NEG_RE.pattern + r"|(?<![A-Za-z])(?:prohibit\w*|forbid\w*|ban(?:s|ned)?|reject\w*|refus(?:e[ds]?|al|ing)|unacceptable|"
                                        r"disallow\w*|discourag\w*|undesirable|unsuitable)(?![A-Za-z])|"
                      r"(?<![A-Za-z])non(?=[\s-]?stack)|不(?=允许|建议|推荐|合)|拒|免(?=于|除)", re.I)
# leave, a wish or a condition: "may be laid flat", "where possible", "可平放" ask for nothing
_LEAVE_RE = re.compile(r"(?<![A-Za-z])(?:may|might|can|could|allowed|permitted|permissible|acceptable|if|whenever|where|provided|prefer\w*|recommended|possible|"
                       r"whether(?!\s+or\s+not)|choice|choose|free\s+to|upright\s+or|vertical(?:ly)?\s+or|or\s+(?:upright|vertical)|"
                       r"when(?!\s+(?:being\s+)?(?:transported|shipped|delivered|loaded|packed|in\s+transit)))(?![A-Za-z])|可(?!靠|能|见|拆)|允许|如(?!下|图|此)|"
                       r"若|当(?!天|日)|建议|推荐|尽量|优先|自行(?:决定|选择|确定|安排)|任选|是否|(?:竖直|立放|竖放)或|或(?:竖直|立放|竖放)", re.I)
# a rule about how high, and not whether at all: "not stacked more than two high", "叠放不得超过两层"
_HOW_HIGH_RE = re.compile(r"(?i)(?:more|higher|greater|longer|heavier)\s+than|(?<![A-Za-z])(?:above|over|beyond|exceed\w*)(?![A-Za-z])|\d|"
                          r"(?<![A-Za-z])(?:two|three|four|five)(?![A-Za-z])|超|以上|高于|多于|[一二两三四五]\s*层")
_FORBIDDEN_AFTER_RE = re.compile(r"(?:\s+(?:of\s+)?(?:[\w-]+\s+){0,4}?(?:(?:is|are|be|shall\s+be|will\s+be)\s+)?(?:(?:not|"
                                 r"never)\s+(?:be\s+)?(?:permitted|allowed|accepted|acceptable)|prohibited|forbidden|banned)(?![A-Za-z])|"
                                 r"[^，,。；;]{0,4}?(?:不允许|禁止|严禁))", re.I)
# a thing the clause does without: "no protective film is required", "need not be packed in stillages", "without padding", "无需熏蒸"
_UNASKED_BEFORE_RE = re.compile(
    r"(?<![A-Za-z])(?:without|instead\s+of|rather\s+than|in\s+(?:lieu|place)\s+of|other\s+than)\s+(?:[\w-]+\s+){0,3}$|"
    r"(?<![A-Za-z])(?:not|never|cannot)\s+(?:[\w-]+\s+){0,2}?(?:pack|transport|deliver|ship|us|plac|suppl|load|requir|provid|need|"
    r"carr)\w*\s+(?:(?!(?:for|from|by|to|of)\s)[\w-]+\s+){0,3}$|"
    r"(?:(?:无需|无须|不必|不需要?|不用)(?:使用|采用|用|放入|放在|放置于?|装入|进行|做)?|(?:不得|不应|不宜|不再|不|禁止|严禁|避免|勿)(?:使用|采用|用))[^。；;，,]{0,3}$|免$", re.I)
_UNASKED_NO_RE = re.compile(r"(?<![A-Za-z])no\s+(?:[\w-]+\s+){0,3}$", re.I)
_UNASKED_AFTER_RE = re.compile(
    r"[^.;,，。；]{0,40}?(?:(?<![A-Za-z])not\s+(?:be\s+)?(?:required|needed|necessary|used|provided|supplied|permitted|allowed|accepted|acceptable|"
    r"suitable|applicable)|"
    r"(?<![A-Za-z])(?:unnecessary|optional|prohibited|forbidden|unacceptable)|不得使用|不宜使用|不采用|不使用|不需要|不适用|禁止使用)", re.I)
_UNASKED_AFTER_NO_RE = re.compile(r"\s*(?:[\w-]+\s+){0,3}?(?:required|needed|necessary|used|provided|supplied|permitted|allowed|accepted)(?![A-Za-z])|"
                                  r"\s*(?:[.;,，。；]|$)", re.I)


def _stretch(sentence: str, start: int, end: int) -> Tuple[int, int]:
    """The part of the sentence that speaks of the words at start:end, with the parts before it when it has no verb of its
    own ("shall not be laid flat, stacked or dragged")."""
    cuts = [m.span() for m in _STRETCH_CUT_RE.finditer(sentence)]
    after = next((a for a, _ in cuts if a >= end), len(sentence))
    before = [b for _, b in cuts if b <= start]
    at = before.pop() if before else 0
    while at and not _MODAL_RE.search(sentence, at, after):
        at = before.pop() if before else 0
    return at, after


_TURNED_AWAY_RE = re.compile(r"(?<![A-Za-z])(?:reject\w*|refus(?:e[ds]|al)|unacceptable|prohibited|forbidden|not\s+(?:be\s+)?(?:accepted|allowed|"
                             r"permitted|acceptable)|sent\s+back)(?![A-Za-z])|拒收|不接受|不予接收|退回", re.I)


# the term is only mentioned, and nobody asks for it: "were tested upright", "falling from the upright position"; or it is what is paid
# for: "upright transport shall be at the cost of", 竖直运输费用 - "shall transport the panels upright at its own cost" is a duty
_MENTIONED_RE = re.compile(r"(?<![A-Za-z])(?:were|was|(?:have|has|had)\s+been|tested|from\s+(?:the\s+|an?\s+)?(?:upright|vertical))(?![A-Za-z])", re.I)
_PAID_RE = re.compile(r"(?i)[^.;,，。；]{0,60}?(?<![A-Za-z])(?:costs?|expense|charg\w+|price|fees?|risk)(?![A-Za-z])")
_PAID_CN_RE = re.compile(r"[^，,。；;]{0,6}?(?:费|成本|风险|单价)")
# "under no circumstances shall panels be laid flat" is a plain "not"; and one "not" holds for all of "shall not be dropped, laid flat or stacked"
_NEVER_RE = re.compile(r"(?i)(?<![A-Za-z])(?:under|in|at|on)\s+(?:absolutely\s+)?no\s+(?:circumstances?|conditions?|case|event|time|account)(?![A-Za-z])")
_SAME_NOT_RE = re.compile(r"(?i)(?:[\s,/]|(?<![A-Za-z])(?:be|been|being|to|or|nor|and|either|laid|lay|lying|flat|down|stack(?:ed)?|tilted|dragged|"
                          r"dropped|leaned|leant|thrown|rolled|"
                          r"bumped|placed|stored|transported|shipped|carried|packed|handled|moved)(?![A-Za-z]))*")
_WHICH_ARE_RE = re.compile(r"(?i)(?<![A-Za-z])(?:that|which|who)\s+(?:are|is|be)\s+(?:\w+\s+){0,2}$")
_THEN_CN_RE = re.compile(r"[^，,。；;]{0,6}?(?:时(?![间段])|的(?=板块|构件|单元|[，,]))")
# ... or the "not" holds for a while only: "shall not be stacked when loaded", "not be laid flat until the sealant has cured"
_FOR_A_WHILE_RE = re.compile(r"(?<![A-Za-z])(?:when(?!\s+(?:being\s+)?(?:transported|shipped|delivered|packed|in\s+transit))|while|if|until|before|after|once|"
                             r"overnight|as\s+long)(?![A-Za-z])|过夜|夜间|长时间", re.I)


def _direction(sentence: str, term: "re.Match[str]", forbidden: "re.Pattern[str]") -> str:
    """What a sentence says of a handling term: "yes" (it asks for it), "no" (it forbids just that: "shall not be laid flat",
    "stacking is not permitted"), "may" (leave, a wish or a condition), or "else": a word turns, lifts or limits it - "need
    not", 不宜, "under no circumstances", "not more than two high", "unless" - and only the sentence itself says it right."""
    clean = _NEVER_RE.sub(lambda m: "not".ljust(len(m.group(0))), _LIMIT_NOT_RE.sub(_spaces, _SURE_LIFT_RE.sub(_spaces, sentence)))
    a, b = _stretch(sentence, term.start(), term.end())
    part = clean[a:b]
    at, end = term.start() - a, term.end() - a
    if _LIFT_RE.search(clean) or _MENTIONED_RE.search(part) or _WHICH_ARE_RE.search(part, 0, at) or _PAID_CN_RE.match(part, end) or (
            not re.search(r"[A-Za-z]{2}", part[:at]) and _PAID_RE.match(part, end)):
        return "else"
    turns = list(_TURN_RE.finditer(part))
    if not turns:
        if not _MODAL_RE.search(part) and _TURNED_AWAY_RE.search(clean, b):
            return "else"               # "panels which arrive laid flat, stacked or unprotected may be rejected"
        return "may" if _LEAVE_RE.search(part) or _SOME_ONLY_RE.search(part) or _THEN_CN_RE.match(part, end) else "yes"
    said = forbidden.search(part) or _FORBIDDEN_AFTER_RE.match(part, end) or (
        turns[0].end() <= at and turns[0].group(0).isascii() and _SAME_NOT_RE.fullmatch(part, turns[0].end(), at))
    # (how high, or for some only: "not more than two high", "stillages over 2 t shall not be stacked")
    bound = _HOW_HIGH_RE.search(part, end) or _SOME_ONLY_RE.search(part, 0, at) or _FOR_A_WHILE_RE.search(part)
    return "no" if len(turns) == 1 and said and not bound else "else"


def _unasked(sentence: str, term: "re.Match[str]") -> bool:
    """Whether the sentence does without the thing it names: "no protective film is required", "无需熏蒸"."""
    a, b = _stretch(sentence, term.start(), term.end())
    clean = _LIMIT_NOT_RE.sub(_spaces, sentence)
    before, after = clean[a:term.start()], clean[term.end():b]
    without = re.search(r"(?i)(?<![A-Za-z])without\s", before)
    if without and _NEG_RE.search(before, 0, without.start()):
        return False                    # "no panel may be lifted without its stillage" asks for the stillage
    return bool(_UNASKED_BEFORE_RE.search(before) or _UNASKED_AFTER_RE.match(after)
                or (_UNASKED_NO_RE.search(before) and _UNASKED_AFTER_NO_RE.match(after))
                or re.search(r"(?i)need(?:s|ed)?\s+not|no\s+need|无需|无须|不必", before))


def _around(sentence: str, term: "re.Match[str]", pattern: "re.Pattern[str]") -> Tuple[str, "re.Match[str]"]:
    """The sentence to judge a term by; of a run-on sentence only the words around the term (the reader stays linear)."""
    if len(sentence) <= MAX_SENTENCE_CHARS:
        return sentence, term
    at = max(0, term.start() - 300)
    near = sentence[at:term.end() + 300]
    return near, pattern.search(near, term.start() - at) or term


_FIRST_TERMS = 6        # occurrences of one term in one sentence that are judged; a tender sentence has one or two


def _handling_terms(body: str, lead: str = "", unasked: Optional[List[str]] = None) -> List[str]:
    """What a clause asks of the packaging, in the clause's own words: "steel stillages", "A-frames", "upright transport",
    "no stacking", "protective film". "Flat rack containers" are containers, not racks. A label is given where the sentence
    says "shall" or "shall not" of just that; a sentence that turns, lifts or limits the term ("need not", "unless", "not more than
    two high") stands there itself, in quote marks. ``unasked`` receives the sentences that do without stillages.
    ``lead``: the line above an item, when it turns the item ("The following are not permitted:")."""
    out: List[str] = []
    if not _HANDLED_RE.search(body):
        return out
    sentences = [f"{lead} {s.strip()}" if lead else s.strip() for s in _SENTENCE_RE.split(body) if s and s.strip()]
    at = len(lead) + 1 if lead else 0

    def terms(pattern: "re.Pattern[str]", sentence: str) -> Iterator[Tuple[str, "re.Match[str]"]]:
        for n, found in enumerate(pattern.finditer(sentence, at)):
            if n >= _FIRST_TERMS:
                return
            yield _around(sentence, found, pattern)

    def asked(sentence: str, found: "re.Match[str]") -> bool:
        if not _unasked(sentence, found):
            return True
        if unasked is not None:
            unasked.append(sentence)
        return False

    for sentence in sentences:
        for near, found in terms(_STILLAGE_RE, sentence):
            if not asked(near, found):
                continue
            noun = found.group(2).lower().rstrip("s")
            words = re.sub(r"[\s,]+", " ", found.group(1)).strip().lower()
            noun = "A-frame" if re.match(r"a[-‐–\s]?frame", noun) else noun
            words = re.sub(r"\ba[\s-]?frame\b", "A-frame", words)
            out.append(f"{words} {noun}s".strip())
    # "each stillage" beside "purpose-made steel stillages" is the same thing
    out = [t for t in dict.fromkeys(out) if not any(o != t and o.endswith(" " + t) for o in out)]
    for pattern, english in _CN_STILLAGE:
        named = next((found.group(0) for sentence in sentences for near, found in terms(pattern, sentence) if asked(near, found)), None)
        if named:
            out.append(f"{english} ({named})")
    for pattern, forbidden, label, no in _HANDLING_LABELS:
        for sentence in sentences:
            for near, found in terms(pattern, sentence):
                name = "face protection" if label == "protection" and _FACE_RE.search(body) else label
                if label.startswith("ISPM") and not _TIMBER_RE.search(near):
                    continue                            # "heat treated" of something else than timber
                if no:
                    how = _direction(near, found, forbidden)
                    if label == "laid flat" and how == "yes" and (re.search(r"(?i)\bonly\b|仅|只", near) or (found.group(0).isascii() and not _MODAL_RE.search(near[:found.start()]))):
                        how = "may"                     # "laid flat only for the last lift", "panels laid flat shall be interleaved"
                    # "stacking rules" says only that there are rules: leave to stack ("may be stacked two high") is one
                    said = no if how == "no" else name if how == "yes" or (how == "may" and label == "stacking rules") else _in_words(near)
                else:
                    said = _in_words(near) if _unasked(near, found) else name
                out.append(said)
    return list(dict.fromkeys(out))


# How many panels go into one stillage, A-frame, crate or pallet: "no more than 4 panels per stillage", "the number of panels per stillage shall not
# exceed 2", "3 per stillage", "每架装 5 块", a table row "Panels per stillage | 2". The plan keeps to the lowest number. The same words about a
# container or a truck are a rule the plan does not know, and so is every number of panels the reader cannot place: these sentences are handed on whole
_PANELS = r"(?:panels?|units?|pieces?|pcs|modules?|elements?)(?![A-Za-z])"
_HOLDER = (r"(?:stillages?|a[-‐–\s]?frames?|(?<!flat )(?<!flat-)racks?|crates?|pallets?|cages?|cassettes?|trolleys?|packages?|box(?:es)?|"
           r"cases?|bundles?|" + _NO_CARRIER.replace("(?<!the )", "") + r"frames?)(?![A-Za-z])")
_BIG_HOLDER = (r"(?:containers?|CTUs?|trucks?|lorr(?:y|ies)|trailers?|vehicles?|deliver(?:y|ies)|shipments?|consignments?|trips?|days?|floors?|levels?|storeys?|"
               r"(?:20|40|45)\s*(?:ft|foot|['’])?\s*-?\s*(?:HQ|HC|GP))(?![A-Za-z])")
_COUNT_WORDS = "(?:" + "|".join([*list(_ONES)[1:], "twenty", "thirty", "forty"]) + ")(?![A-Za-z])"
_N = r"(?<![\d.,/A-Za-z£$€¥])(?P<n>\d{1,3}(?![\d.,/]*\d)|" + _COUNT_WORDS + r")(?:\s*\(\s*\w{1,6}\s*\))?"
_NOS = r"(?:(?:nos?\.?|pcs\.?|off|x|×)\s*(?:of\s+)?)?"
_WORDS = r"(?:(?!(?:per|each|every|and|or|in|on|of|for|with|to|than)\s)[\w'’-]+\s+)"
_ONE_OF = r"(?:(?:per|each|every|any|one|an?|single|/)\s*" + _WORDS + r"{0,3}?" + _HOLDER + ")"
_ANYTHING = r"(?:[^.;]|(?<=max)\.|(?<=no)\.|(?<=nos)\.)"             # ("max. 2 panels" goes on behind the stop)
_COUNT_RES = tuple(re.compile(p, re.I) for p in (
    # "four panels per stillage", "6 units shall be placed in one stillage"
    _N + r"\s*" + _NOS + _WORDS + r"{0,2}?" + _PANELS + r"(?P<between>[^.;:|]{0,60}?)(?<![A-Za-z])(?:(?:per|each|every|any|one|a|an|the|to|in|on|into|onto)\s+)" + _WORDS + r"{0,2}?" + _HOLDER,
    # "each A-frame shall carry a maximum of four (4) panels", "Stillages shall not hold more than three units", "Stillages: max. 2 panels each"
    _HOLDER + r"(?P<between>\s*[:,–-]" + _ANYTHING + r"{0,30}?|[^.;]{0,30}?(?<![A-Za-z])(?:hold\w*|carr\w+|contain\w*|tak\w+|accommodat\w*|ha(?:ve|s|ving)|load\w*|"
              r"pack\w*|fill\w*|stor\w+|with|of|for|receiv\w+|limited|"
    r"exceed\w*|than|max\w*|most)(?![A-Za-z])" + _ANYTHING + r"{0,40}?)" + _N + r"\s*" + _NOS + _WORDS + r"{0,2}?" + _PANELS,
    # "the number of panels per stillage shall not exceed 2", "Maximum number of panels per stillage | 2"
    _PANELS + r"\s*(?:\w+\s+)?(?:per|in|on|to|/)\s*(?:(?:each|every|any|one|an?|the|single)\s+)?" + _WORDS + r"{0,2}?" + _HOLDER
    + r"(?P<between>(?:[\s|:：=,()≤<一-鿿-]|(?<![A-Za-z])(?:shall|must|should|is|are|be|not|no|exceed|more|than|limited|limits?|allowed|permitted|restricted|fixed|to|"
      r"max(?:imum)?|at|most|of|up|"
    r"nos?|number|quantity|when|loaded)(?![A-Za-z])\.?)*)"
    + _N + r"(?!\s*(?:mm|cm|m|kgs?|t|te|tonnes?|tons?|%|°|days?|hours?|hrs?|weeks?|high|layers?|tiers?|floors?|levels?)(?![A-Za-z]))",
    # "packed 3 per stillage", "4 nos./stillage", "three to a crate"
    _N + r"\s*(?:nos?\.?|pcs\.?|off|max(?:imum|\.)?|panels?|units?)?\s*(?P<between>)(?:" + _ONE_OF + r"|(?:to|in|on)\s+(?:each|every|an?|one)\s+" + _WORDS + r"{0,2}?" + _HOLDER + ")"))
_CN_N = r"(?<![\d.])(?P<n>\d{1,3}(?![\d.]*\d)|[一二两三四五六七八九十]{1,3})\s*(?:个|张)?\s*"
_CN_RANGE = r"(?:(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*(?:块|片)?\s*(?:~|～|-|–|—|至|到|或)\s*)?"
_CN_PANELS = r"(?:块|片|件|樘|榀|单元|板)"
_CN_HOLDER = r"(?:每|单|一|各)(?:一)?(?:个|只|套|件|台|座)?\s*(?:(?:stillage|crate|rack|pallet|a-?frame|frame)s?|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|" + _CN_CARRIER + r"|木箱|包装箱|板条箱|(?<!装)箱(?![重体])|托盘?|铁?笼|包(?!装))"
_CN_COUNT_RES = tuple(re.compile(p, re.I) for p in (
    # "每架装 5 块", "每个 A 字架最多放 4 块", "每托不多于 6 块", "每架块数 | 不超过 6 块", "每架以4～6块为宜"
    _CN_HOLDER + r"(?P<between>[^。；;\d一二两三四五六七八九十柜车批层吨重]{0,20}?)" + _CN_RANGE + _CN_N + _CN_PANELS + r"(?!\s*[/／每])",
    # "周转架装板数量 | 最多4块"
    r"(?:A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|" + _CN_CARRIER + r"|木箱|包装箱|托盘)(?P<between>\s*(?:最多|最大|可|应|内|上|应最多|限)?"
    r"(?:装|放|载|容)[^。；;\d一二两三四五六七八九十柜车批层吨重]{0,16}?)" + _CN_N + r"(?:块|片|件|樘|榀)(?!\s*[/／每])",
    # "每架装板数量 | 6"
    _CN_HOLDER + r"(?P<between>(?:[\s|:：≤为应最多大不得超过于允许的装放载板块单元数量])*(?:数量?|不(?:得|应|宜)?(?:超过|大于|多于)|最多|≤)[\s|:：]*)" + _CN_N + r"(?=\s*(?:$|[。；;，,|)）]|块|片|件|樘|榀))",
    # "每5块装一架", "6块/架"
    r"(?:每|按|以)\s*" + _CN_N + _CN_PANELS + r"\s*(?P<between>[^。；;，,\d柜车]{0,4}?)(?:[/／]|一|1\s*)\s*(?:个|只)?\s*(?:" + _CN_CARRIER + r"|木?箱|托|包(?!装))",
    _CN_N + _CN_PANELS + r"\s*(?P<between>)[/／每]\s*(?:" + _CN_CARRIER + r"|木?箱|托|包(?!装))"))
_AT_LEAST_RE = re.compile(r"(?<![A-Za-z])(?:at\s+least|min(?:imum|\.)?|(?:not|no)\s+(?:less|fewer)|(?:less|fewer)\s+than|below|under|or\s+more|and\s+(?:above|over|"
                          r"more))(?![A-Za-z])|"
                          r"至少|最少|不(?:得|应|能|宜)?(?:少于|低于|小于)|(?<!不)(?:少于|小于|低于|不足)|及?以上|起", re.I)
_CLAUSE_NO_RE = re.compile(r"^\s*(?:(?i:clause)\s+)?(?:\d{1,3}(?:\.\d{1,3})+|[A-Z]{1,2}\d{0,2}(?:[./]\d{1,3}){1,3}|\d{1,3}[.、)](?=\s))(?:\([a-z0-9]{1,3}\))*\s*")
# numbers that count nothing: a type, a length, a time, a clause
_NOT_A_COUNT_RE = re.compile(r"(?i)(?:clause|section|table|item|ISPM|ISO|level|no\.)\s*[\d.]+|" + r"(?:20|40|45)\s*-?\s*(?:ft|foot|feet|['’]|HQ|HC|GP|尺|"
                             r"英尺)[^,.;，。；]{0,12}?(?=containers?|柜|\s|[,.;，。；]|$)|\d+(?:\.\d+)?\s*(?:mm|cm|m|kgs?|t|te|tonnes?|tons?|%|days?|hours?|"
                             r"hrs?|weeks?|months?|am|pm|a\.m|p\.m|吨|公斤|千克|米|毫米|厘米|天|小时|日|月|层)(?![A-Za-z])|\d{1,2}[:：]\d\d")
_CN_BIG_RE = re.compile(r"[每单整一各同](?:个|只|辆|台)?\s*(?:集装箱|货柜|柜|货?车|卡车|车次|\d\d\s*(?:HQ|GP|尺|英尺)[^，。；;]{0,6}?柜?)|(?:柜内|车内|集装箱内)", re.I)
_CN_PER_BIG_RE = re.compile("(?:" + _CN_BIG_RE.pattern + r")[^。；;，,\d一二两三四五六七八九十]{0,20}?" + _CN_N + r"(?:块|片|件|樘|榀|单元|板|架|箱|托)", re.I)
_CN_COUNTED_RE = re.compile(_CN_N + r"(?:块|片|件|樘|榀|单元|板|架|箱|托|个?" + _CN_CARRIER + ")", re.I)
_EN_COUNTED_RE = re.compile(_N + r"\s*" + _NOS + _WORDS + r"{0,3}?(?:" + _PANELS + "|" + _HOLDER + ")", re.I)
_BIG_HOLDER_RE = re.compile(r"(?<![A-Za-z])(?:containers?|CTUs?|trucks?|lorr(?:y|ies)|trailers?|vehicles?|(?:20|40|45)\s*(?:ft|foot|['’])?\s*-?\s*(?:HQ|HC|"
                            r"GP))(?![A-Za-z])", re.I)
_PER_BIG_RE = re.compile(_N + r"\s*(?:nos?\.?|pcs\.?|max\.?)?\s*(?:per|/|to\s+(?:a|each)|in\s+each)\s*(?:" + _WORDS + r"{0,2})" + _BIG_HOLDER, re.I)
_PER_BIG_THEN_RE = re.compile("(?:" + _PANELS + "|" + _HOLDER + r")\s*(?:per|in|on|/)\s*(?:(?:each|every|any|one|a|the)\s+)?" + _WORDS + r"{0,2}?(?:containers?|trucks?|lorr(?:y|ies)|trailers?|vehicles?)"
                              r"(?![A-Za-z])[^.;]{0,40}?" + _N, re.I)
# the size of what the panels stand in: "Stillages shall not be higher than 1.8 m", "架体外形尺寸不得超过 4.5 m × 1.1 m × 2.3 m"
_SIZE_WORD_RE = re.compile(r"(?<![A-Za-z])(?:high|higher|height|tall|taller|wide|wider|width|long|longer|length|deep|deeper|depth|sizes?|dimensions?|footprint|"
                           r"overall|envelope|exceed\w*|larger|"
                           r"bigger|measur\w+)(?![A-Za-z])|[高宽长深]|尺寸|外形", re.I)
_SIZE_FIGURE_RE = re.compile(r"(?<![\d.])\d[\d,]*(?:\.\d+)?\s*(?:(?:mm|cm|m|met(?:re|er)s?|ft|feet)(?![A-Za-z])|米|公尺|毫米|厘米)|(?<![\d.])\d[\d,.]*\s*(?:mm|"
                             r"m)?\s*[x×X*]\s*\d[\d,.]*", re.I)
_SIZED_RE = re.compile(r"(?P<holder>(?<![A-Za-z])" + _HOLDER + r"|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|" + _CN_CARRIER + r"|木箱|包装箱|托盘)|(?<![A-Za-z])(?:" + _PANELS
                       + r"|glass|vehicles?|lorr(?:y|ies)|trucks?|trailers?|containers?|gates?|access|roads?|bays?|clearance|headroom|lifts?|hoists?|doors?|openings?|"
                         r"aisles?|gaps?|pads?|bearers?|battens?|"
                       r"spacers?|strips?|floors?|ground|cranes?|radius)(?![A-Za-z])|板块|单元|玻璃|车|集装箱|柜|大门|门洞|通道|净空|道路|塔吊|垫|间距|间隔|距离|地面|楼面", re.I)


# "not less than 4 and not more than 6 panels per stillage", "不少于 4 块、不多于 6 块": the second number is the most
_FROM_TO_RE = re.compile(r"(?i)(?:(?:not|no)\s+(?:less|fewer)\s+than|at\s+least|min(?:imum|\.)?)\s+\w{1,6}\s+(?:panels?\s+|units?\s+)?(?:and|but|or|,)\s*(?=(?:not|"
                         r"no)\s+more|at\s+most|max|up\s+to)|"
                         r"(?:不(?:得|应|宜)?(?:少于|低于)|至少|最少)\s*[\d一二两三四五六七八九十]{1,3}\s*(?:块|片|件)?\s*[、，,且并和及]{1,2}\s*(?=不|最多|至多)")


_IN_HOLDER_RE = re.compile("(?<![A-Za-z])(?:" + _HOLDER + r"|(?:stacks?|piles?|on\s+top|high)(?![A-Za-z]))|" + _CN_HOLDER + r"|A\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|" + _CN_CARRIER
                           + "|木箱|托盘|[叠摞垛]", re.I)
# "Units per stillage | 2 (Tower B: 3)", "每架装板数量": a number that stands with these words and was not read
_PER_HOLDER_RE = re.compile(_PANELS + r"\s*(?:\w+\s+)?(?:per|/)\s*(?:(?:each|an?|one)\s+)?" + _WORDS + r"{0,2}?" + _HOLDER + r"[^.;。；]{0,40}?\d|"
                            + _CN_HOLDER + r"[^。；;，,\d]{0,6}?(?:块数|数量)[^。；;\d]{0,12}\d", re.I)
_LOADED_RE = re.compile(r"cassette|stillage|frame|rack|crate|pallet|cage|trolley|package|box|case|bundle|panel|unit|piece|pcs|module|架|箱|托|笼|块|片|件|樘|榀", re.I)
_ANY_NUMBER_RE = re.compile(r"\d|[一二两三四五六七八九十]|(?<![A-Za-z])(?:" + _COUNT_WORDS + ")", re.I)


_PER_SIDE_RE = re.compile(r"[\s,]*(?:(?:per|on|to)\s+(?:(?:each|either|one|a|the|both)\s+)?(?:sides?|faces?|layers?|tiers?)(?![A-Za-z])|[每两单各]\s*[侧边面层])|[每两单各]\s*[侧边面层]", re.I)


def _count(written: str) -> Optional[int]:
    word = written.lower()
    number = _ONES.get(word) or _TENS.get(word) or (_cn_number(written) if not word.isascii() or word.isdigit() else None)
    return int(number) if number and 1 <= number <= 60 else None


def _is_most(sentence: str, start: int, end: int) -> bool:
    """Whether the number of a sentence is the most a holder takes: not "at least 4", "fewer than 5", "stillages with more than 4 panels shall be
    braced", "need not", nor a rule for some panels only ("panels over 3 m: 2 per stillage")."""
    near = sentence[max(0, start - 40):end + 12]
    clean = _LIMIT_NOT_RE.sub(_spaces, _NO_SUBJECT_UPPER_RE.sub(_spaces, sentence))
    if _AT_LEAST_RE.search(near) or _lifted(sentence) or _SOME_ONLY_RE.search(clean):
        return False
    return not _NEG_RE.search(clean, max(0, start - 40), end + 12) and not _POSITIVE_COMPARISON_RE.search(clean, max(0, start - 40), end)


def _loading_rules(body: str) -> Tuple[Optional[int], List[str]]:
    """(the most panels one stillage, A-frame, crate or pallet may hold - the lowest number -, the sentences that set a number the plan does not
    keep): panels or stillages per container or truck, the size of a stillage or crate, and a number of panels the reader cannot place."""
    most: List[int] = []
    rules: List[str] = []
    counts: List[Tuple[int, str]] = []
    if not _LOADED_RE.search(body):
        return None, []
    for sentence in _SENTENCE_RE.split(_CLAUSE_NO_RE.sub("", body)):
        if not sentence or len(sentence) > MAX_SENTENCE_CHARS or not _LOADED_RE.search(sentence) or not _ANY_NUMBER_RE.search(_MASS_RE.sub(" ", sentence)):
            continue
        read, unsure, written = [], False, sentence
        sentence = _FROM_TO_RE.sub(_spaces, sentence)

        plain = _NOT_A_COUNT_RE.sub(_spaces, _WORD_MASS_RE.sub(_spaces, _CN_MASS_RE.sub(_spaces, _MASS_RE.sub(_spaces, sentence))))
        big = "集装箱" in sentence or "柜" in sentence
        for pattern in (*_COUNT_RES, *_CN_COUNT_RES):
            for m in pattern.finditer(plain):
                between, number = m.group("between"), _count(m.group("n"))
                if number is None or re.search(r"(?i)" + _BIG_HOLDER, between) or re.search("柜|车|集装箱|批", between):
                    continue
                if big and re.match(r"[每单一各]一?(?:个|只)?\s*箱", m.group(0)):
                    continue                    # "采用40HQ集装箱，每箱装 20 块": the container's
                if pattern is _COUNT_RES[-1] and (_MONEY_RE.search(sentence) or not re.search(r"(?i)pack|load|hold|carr|contain|plac|stand|ship|panel|unit|module|max|"
                                                                                              r"most|exceed", sentence)):
                    continue                    # "storage is charged at 15 per stillage per week"
                # ("每个A字架每侧放3块" is six in the frame: a number per side is a person's to read)
                if _PER_SIDE_RE.search(between) or _PER_SIDE_RE.match(sentence, m.end()):
                    unsure = True
                elif _is_most(sentence, m.start(), m.end()):
                    read.append(number)
                else:
                    unsure = True
        most += read
        counts += [(number, _plain_words(written)) for number in read[:1]]
        counted = [m for m in (*_EN_COUNTED_RE.finditer(plain), *_CN_COUNTED_RE.finditer(plain)) if m.group("n").lower() not in ("one", "一")
                   or re.search(r"(?i)(?:only|than|exceed|most|仅|只|超过|最多)\s*$", plain[max(0, m.start() - 8):m.start()])]
        others = [m for m in counted if _count(m.group("n")) not in read]
        per_big = _PER_BIG_RE.search(plain) or _PER_BIG_THEN_RE.search(plain) or _CN_PER_BIG_RE.search(plain) or (others and (_BIG_HOLDER_RE.search(plain) or _CN_BIG_RE.search(plain)))
        in_holder = counted and _IN_HOLDER_RE.search(plain) and re.search("(?i)" + _PANELS + "|" + _CN_PANELS, plain)
        if per_big or (not read and (unsure or in_holder or _PER_HOLDER_RE.search(plain))) or _sized(sentence):
            rules.append(_plain_words(written))
    if len({number for number, _ in counts}) > 1:       # "not more than 5 panels. For Tower B ... not more than 3": the plan keeps the lower one for all
        rules += [said for _, said in counts]
    return min(most, default=None), list(dict.fromkeys(rules))


def _sized(sentence: str) -> bool:
    """Whether a sentence limits the size of a stillage, a crate or a pallet: the noun before the length is the holder's."""
    for figure in list(_SIZE_FIGURE_RE.finditer(sentence))[:_FIRST_TERMS]:
        before = list(_SIZED_RE.finditer(sentence, 0, figure.start()))
        named = before[-1] if before else _SIZED_RE.search(sentence, figure.end())
        if named and named.group("holder") and _SIZE_WORD_RE.search(sentence, max(0, min(named.start(), figure.start()) - 40), min(len(sentence), max(named.start(), figure.end()) + 20)):
            return True
    return False


def most_panels(body: str) -> Optional[int]:
    """The most panels one stillage, A-frame, rack or crate may hold by this clause (the lowest number), or None."""
    return _loading_rules(body)[0]
def asks_for_stillages(terms: Sequence[str]) -> bool:
    """Whether handling terms ask for upright transport or for a frame that holds the panels. A quoted sentence asks for nothing."""
    return any(not _is_quote(t) and (t == "upright transport" or re.search(r"stillages|A-frames|racks|frames|trolleys|cages", t)) for t in terms)


_MAX_TERMS = 12         # terms of one clause a statement lists; a tender clause has a handful
_VAGUE_HOURS_RE = re.compile(r"(?i)delivery hours|(?:working|site) hours|(?:进场|到场|送货|卸[货车])时间|(?:进入|驶入)(?:施工)?(?:工地|现场|场地)")


def _plain_words(sentence: str) -> str:
    """A sentence without its clause number and its table bars."""
    plain = re.sub(r"\s*\|\s*", " | ", re.sub(r"\s+", " ", sentence)).strip(" |")
    plain = re.sub(r"^[\d.]+(?:\([a-z0-9]{1,3}\))?\s*\|\s*", "", plain)
    if re.match(r"\d{1,3}\s*(?:[A-Za-z]|[一-鿿])", plain):
        return plain                    # "3 panels per side of each A-frame": a number that counts, no clause's
    return _title_of(plain) or plain


def _in_words(sentence: str) -> str:
    """A sentence quoted as a term: "Panels need not be transported upright."."""
    return f'"{_quote(_plain_words(sentence), 240)}"'


def _is_quote(term: str) -> bool:
    return term.startswith('"')


# hours for which somebody must say yes first, or that lie outside the ordinary ones: "Deliveries from 5 pm to 10 pm need prior approval",
# "Out-of-hours deliveries (18:00 - 22:00) can be arranged"
_BY_FAVOUR_RE = re.compile(r"(?<![A-Za-z])(?:approvals?|consent|permission|permits?|escorts?|dispensation|(?:can|may|must|shall|"
                           r"to)\s+be\s+(?:specially\s+)?arranged(?=\s+(?:with|by|in)|[.,;]|$)|"
                           r"by\s+(?:\w+\s+)?(?:arrangement|request)|on\s+request|out[\s-]+of[\s-]+(?:\w+[\s-]+)?hours|after[\s-]+hours|overtime|extended\s+hours)(?![A-Za-z])|"
                           r"批准|同意|许可|审批|报批|特批|加班|非工作时间|协商|另行", re.I)
# hours of the site and not of its deliveries: "The site is open from 8 am to 6 pm, but deliveries ..."
_SITE_OPEN_RE = re.compile(r"(?<![A-Za-z])(?:(?:site|gates?|office|building|mall|shops?|school)\s+(?:is|are|will\s+be|shall\s+be)\s+(?:normally\s+)?(?:open|closed|"
                           r"manned|in\s+operation)|"
                           r"(?:working|site|opening|operating|business|office|school)\s+hours)(?![A-Za-z])|(?:开放|营业|办公|作业|施工|工作|上班)时间", re.I)
_ONE_CLOCK_RE = re.compile(r"(?<![\d.:])(?:(?:2[0-3]|[01]?\d)[.:][0-5]\d\s*(?:am|pm|a\.m|p\.m|hrs?)|(?:2[0-3]|[01]?\d):[0-5]\d|(?:1[0-2]|0?[1-9])\s*(?:am|pm|a\.m|"
                           r"p\.m|noon)|(?:[01]\d|2[0-3])[0-5]\d\s*(?:hrs?|hours)|noon|midnight)(?![A-Za-z\d])|"
                           r"(?<!\d)(?:2[0-4]|[01]?\d)\s*(?:[:：]\s*[0-5]\d|[点时](?!间|段|内))", re.I)


def _hours_terms(sentence: str, ranges: Sequence[Tuple[int, str]]) -> List[Tuple[int, str]]:
    """The hours of a sentence with their direction: "delivery hours 9 am to 5 pm", "no deliveries between 7.30 am and 9.30 am".
    A range without a verb goes with its neighbour ("no deliveries 7 to 9 am, 5 to 8 pm"). Where the direction is not plain -
    "only outside 07:30 to 09:30", "except", "closed", a "not" about something else - the sentence stands there itself."""
    quote = [(ranges[0][0], _in_words(sentence))]
    own = re.search(r"(?i)(?<![A-Za-z])(?:working|site)\s+hours(?![A-Za-z])", sentence) if not _DELIVERY_WORD_RE.search(sentence) else None
    name = re.sub(r"\s+", " ", own.group(0)).lower() if own else "delivery hours"
    clean = _LIMIT_NOT_RE.sub(_spaces, _SURE_LIFT_RE.sub(_spaces, sentence))
    if (_EITHER_HOURS_RE.search(clean) and not re.search(r"(?i)avoid|避开|避免|错开", clean)) or (
            re.search(r"(?i)(?<![A-Za-z])peak(?![A-Za-z])|高峰", clean) and not _SHUT_RE.search(clean)) or _LIFT_RE.search(clean) or _SOME_ONLY_RE.search(clean) \
            or not _HOURS_ABOUT_RE.search(sentence) or _BY_FAVOUR_RE.search(clean) or _ONE_CLOCK_RE.search(_HOURS_RE.sub(" ", clean)):
        return quote                            # ("... from 8 am to 6 pm, but deliveries shall arrive before 4 pm": two times, and only one is the deliveries')
    cuts = [0] + [m.end() for m in _HOURS_PART_RE.finditer(clean)] + [len(clean)]
    parts = []
    for a, b in zip(cuts, cuts[1:]):
        part = _HOURS_RE.sub(" ", clean[a:b])
        shut = _SHUT_RE.search(part)
        rest = part[:shut.start()] + part[shut.end():] if shut else part
        if _NEG_RE.search(rest) or (shut and not _DELIVERY_WORD_RE.search(sentence) and not re.search(r"(?i)enter|entry|access|gate|(?:un|off)load|进入|"
            r"驶入|入场|通行|卸|收货|接收", sentence)):
            return quote                        # "noisy work is not allowed between 10 pm and 7 am"
        times = [r for r in ranges if a <= r[0] < b]
        if times and not own and _SITE_OPEN_RE.search(part) and not _DELIVERY_WORD_RE.search(part):
            return quote                        # "Site working hours are 8 am to 6 pm; deliveries ..."
        if times and not shut and _BE_OR_MODAL_RE.search(part) and not _OPEN_RE.search(part):
            return quote                        # "vehicles arriving between 11 pm and 6 am will be turned away"
        if times and not shut and not _BE_OR_MODAL_RE.search(part) and not _HOURS_LABEL_RE.search(clean[a:times[0][0]]) \
                and re.search(r"[A-Za-z]{2}", _HOURS_FILLER_RE.sub(" ", clean[a:times[0][0]])):
            return quote                        # "charges apply between ...", "refrain from delivering between ..."
        if times and not shut and len(re.findall(r"[一-鿿]", _CN_HOURS_WORDS_RE.sub("", part))) >= 2:
            return quote                        # "7:00至9:00送货加收费用"
        verb = _VERB_RE.search(re.sub(r"(?i)\bto\b", " ", part))
        parts.append(["no" if shut else "yes" if verb else "", times, bool(shut and _NO_DELIVERY_RE.search(part))])
    out: List[Tuple[int, str]] = []
    for i, (how, times, _said) in enumerate(parts):
        if times and not how:
            near = [p for p in parts[:i][::-1] if p[0] and p[1]] or [p for p in parts[i + 1:] if p[0]]
            how = near[0][0] if near else "yes"
            if near:
                near[0][2] = True
        out += [(at, f"{'no deliveries' if how == 'no' else name} {written}") for at, written in times]
    if any(how == "no" and not times and not said for how, times, said in parts):
        return quote                            # a "no" without hours of its own ("..., no deliveries when it rains")
    return out


def _sentence_at(body: str, at: int) -> str:
    """The sentence of a clause that holds this place."""
    begin = 0
    for m in _SENTENCE_RE.finditer(body):
        if m.end() > at:
            return body[begin:m.start()].strip()
        begin = m.end()
    return body[begin:].strip()


def _access_terms(body: str, lead: str = "") -> List[str]:
    """Site access terms in the clause's own words, delivery hours in full and with their direction ("delivery hours between
    9.30 am and 4.30 pm on weekdays", "no deliveries between 7.30 am and 9.30 am"), the height of the gate with its figure, in the
    order the clause gives them. ``lead``: the line above an item, when it turns the item ("No deliveries are allowed:")."""
    found: List[Tuple[int, str]] = []
    hours = []
    timed = bool(_TIME_CONTEXT_RE.search(body) or (lead and _TIME_CONTEXT_RE.search(lead)))
    ends = [m.end() for m in _SENTENCE_RE.finditer(body)] + [len(body)] if timed else []
    ranges: Dict[int, List[Tuple[int, str]]] = {}
    for m in _HOURS_RE.finditer(body) if timed else ():
        written = re.sub(r"\s+", " ", m.group(0)).strip(" ,(的")
        written = written if re.search(r"\bm\.$", written) else written.rstrip(".")         # "4.30 p.m." keeps its stop, "Saturdays." does not
        # clock times only: "1:50 to 1:100" is a drawing scale, "4.10 to 4.12" are clauses
        if _RATIO_WORD_RE.search(body, max(0, m.start() - 40), m.start()):
            continue
        if not re.search(r"(?i)a\.?m|p\.?m|hrs?|hours|noon|midnight|[:：点时]", written):
            continue
        hours.append(m.span())
        ranges.setdefault(bisect.bisect_right(ends, m.start()), []).append((m.start(), written))
    for n, listed in ranges.items():
        at = ends[n - 1] if n else 0
        sentence, first = body[at:ends[n]].rstrip(), at
        if lead and not n:
            sentence, first = f"{lead} {sentence}", at - len(lead) - 1
        if len(sentence) > MAX_SENTENCE_CHARS or len(listed) > _MAX_TERMS:
            found.append((listed[0][0], _in_words(sentence)))      # a run-on sentence is not taken apart
            continue
        found += [(place + first, term) for place, term in _hours_terms(sentence, [(p - first, w) for p, w in listed])]
    for pattern in (_NO_DELIVERY_RE, _NO_DELIVERY_AT_RE) if timed else (_NO_DELIVERY_RE,):
        for m in pattern.finditer(body):
            if any(a < m.end() and m.start() < b for a, b in hours[:_MAX_TERMS]):
                continue                # its hours are read in full above
            hours.append(m.span())
            written = re.sub(r"\s+", " ", m.group(0)).strip()
            found.append((m.start(), written[:1].lower() + written[1:]))
    for m in _HEIGHT_RE.finditer(body) if re.search(r"(?i)headroom|clear|height|higher|taller|高|装", body) and _WAY_IN_RE.search(body) else ():
        hours.append(m.span())
        found.append((m.start(), f"vehicle height {m.group('high')}" if m.group("high") else re.sub(r"\s+", " ", m.group(0)).strip()))
    hours.sort()
    starts = [a for a, _ in hours]
    for m in _SITE_ACCESS_RE.finditer(body):
        before = bisect.bisect_left(starts, m.end())
        if before and hours[before - 1][1] > m.start():
            continue                    # part of the delivery hours already read in full
        if m.group(0)[:1].isdigit() and (not timed or _RATIO_WORD_RE.search(body, max(0, m.start() - 40), m.start())):
            continue
        label = _access_label(m.group(0))
        if re.search(r"(?i)exceed$", label):
            if _has_mass(body[m.end():m.end() + 60]):
                continue                    # "Vehicles shall not exceed 18 tonnes gross": the mass is said as a mass
            label = _in_words(_sentence_at(body, m.start()))
        found.append((m.start(), label))
    if timed:
        # "deliveries shall arrive before 4 pm", "40HQ containers will not be allowed to enter the site before 9 am": one time alone, in its own words
        for m in list(_ONE_CLOCK_RE.finditer(body))[:_MAX_TERMS]:
            before = bisect.bisect_left(starts, m.end())
            said = _sentence_at(body, m.start())
            if not (before and hours[before - 1][1] > m.start()) and len(said) <= MAX_SENTENCE_CHARS and (_HOURS_ABOUT_RE.search(said) or _names_container(said)) \
                    and not _RATIO_WORD_RE.search(body, max(0, m.start() - 40), m.start()):
                found.append((m.start(), _in_words(said)))
    terms = list(dict.fromkeys(t for _, t in sorted(found)))
    quoted = [t for t in terms if _is_quote(t)]
    # "delivery hours" (or 进场时间) says less than "delivery hours 08:00 to 17:00": the specific one is kept; what a quoted
    # sentence says already is not said twice
    vague = _VAGUE_HOURS_RE if quoted or any(t.startswith(("delivery hours ", "working hours ", "site hours ", "no deliveries ")) for t in terms) else None
    terms = [t for t in terms if not (vague and vague.fullmatch(t)) and not any(q != t and t.lower() in q.lower() for q in quoted)]
    return terms[:_MAX_TERMS] + ([f"and {len(terms) - _MAX_TERMS} more"] if len(terms) > _MAX_TERMS else [])


def _floor_rules(body: str) -> List[str]:
    """The sentences that say which floors may share a container, quoted: the plan does not know them."""
    if not re.search(r"(?i)floor|stor(?:ey|y|ies)|level|zone|elevation|层", body):
        return []
    return [_in_words(s) for s in _SENTENCE_RE.split(body)
            if s and len(s) <= MAX_SENTENCE_CHARS and _FLOOR_MIX_RE.search(s) and _ONE_LOAD_RE.search(s) and _HOLDS_GOODS_RE.search(s)][:3]


# a clause about the goods on their way, whatever its heading: covered in transit, inspected on arrival, insured, kept on site
_GOODS_ON_THE_WAY_RE = re.compile(
    r"(?<![A-Za-z])(?:(?:up)?on\s+(?:arrival|receipt|delivery)|in\s+transit|(?:un|off)[\s-]?load\w*|transit\s+damage|transport\s+insurance|marine\s+insurance|"
    r"stillages?|crat(?:es?|ing)|a-frames?|"
    r"(?:pack(?:ed|ing|aging)?|transport(?:ed|ation|ing)?|shipp?(?:ed|ing|ment|ments)|deliver(?:ed|y|ies)|stor(?:ed|age)|haul(?:age|ed)|convey(?:ed|ance)|"
    r"consignments?)(?![A-Za-z])[^.;]{0,120}?"
    r"(?<![A-Za-z])(?:panels?|units?|goods|materials?|cargo|site|vehicles?|lorr(?:y|ies)|trucks?|damaged?)|"
    r"(?:panels?|units?|goods|materials?|cargo|vehicles?|lorr(?:y|ies)|trucks?)(?![A-Za-z])[^.;]{0,120}?(?<![A-Za-z])(?:pack(?:ed|ing|aging)?|transport(?:ed|ation|"
    r"ing)?|shipp?(?:ed|ing|ment)|"
    r"deliver(?:ed|y|ies)|stored?|storage|arriv\w+))(?![A-Za-z])|"
    r"包装|运输|装运|装车|卸[货车]|到货|送货|交货|搬运|发货|成品保护|(?:板块|材料|货物|货|构件|单元|[架箱柜车]|成品)[^。；;]{0,30}(?:到场|进场|供应|堆放|存放|仓储|保管|破损)|"
    r"(?:到场|进场|供应|堆放|存放|仓储|保管|破损)[^。；;]{0,30}(?:板块|材料|货物|构件|单元|成品)", re.I)
# a clause that lets a thing go: "deliveries need not follow the installation sequence", "no packing plan need be submitted"
_NEEDLESS_RE = re.compile(r"(?<![A-Za-z])(?:need(?:s|ed)?\s+not|no\s+(?:need|requirement|obligation)|"
                          r"no\s+(?:[\w'’-]+\s+){1,5}?(?:needs?\s+(?:to\s+)?be|(?:is|are)\s+(?:required|needed|necessary))|"
                          r"not\s+(?:be\s+|strictly\s+)?(?:required|necessary|needed|mandatory|compulsory|obligatory|applicable)|unnecessary|"
                          r"optional)(?![A-Za-z])|needn['’]t|无需|无须|不必|不需|不要求|不作要求", re.I)


def _needless(body: str, pattern: "re.Pattern[str]") -> List[str]:
    """The sentences that name a thing only to say that it is not asked for; [] when another sentence asks for it."""
    if not _NEEDLESS_RE.search(body):
        return []
    named = [s.strip() for s in _SENTENCE_RE.split(body) if s and pattern.search(s)]
    return named if all(_NEEDLESS_RE.search(s) for s in named) else []


def _notice_terms(body: str) -> List[str]:
    """How a delivery is announced: "three working days' notice", "48 hours in advance", "delivery booking system"."""
    if not _DELIVERY_WORD_RE.search(body):
        return []
    needless = [*_needless(body, _NOTICE_RE), *_needless(body, _BOOKING_RE)]
    if needless:
        return list(dict.fromkeys(_in_words(s) for s in needless))
    return list(dict.fromkeys(re.sub(r"\s+", " ", m.group(0)).strip() for pattern in (_NOTICE_RE, _BOOKING_RE)
                              for m in pattern.finditer(body)))


# "insurance from warehouse to warehouse", 仓至仓: how far an insurance or a freight rate goes, and no storage
_WAREHOUSE_TO_RE = re.compile(r"(?i)(?:from\s+)?(?:the\s+)?warehouse[\s-]*(?:to|-|–|/)[\s-]*(?:the\s+)?(?:warehouse|site|port|door)|(?:door|port|"
                              r"factory)[\s-]*to[\s-]*warehouse|仓(?:库)?[至到]仓(?:库)?")


def _storage_text(body: str) -> str:
    """The sentences of a clause that say where panels may be kept: "no storage on Site", "an off-site holding yard"."""
    said = [s.strip() for s in _SENTENCE_RE.split(body) if s and _STORAGE_RE.search(_WAREHOUSE_TO_RE.sub(" ", s)) and _STORED_GOODS_RE.search(s)]
    return (_quote(body) if len(body) <= 300 else _quote(" ... ".join(said), 400)) if said else ""


def _nobody_took(body: str, around_transport: bool, in_chapter: bool) -> bool:
    """The safety net: whether a clause that no kind took has a mass or container term in a transport / packing context."""
    from packing_assistant.tools.tender_parse import _CONTAINER_RE

    plain = _STRUCTURAL_LOAD_RE.sub(" ", body)
    container_term = bool(_CONTAINER_TERM_RE.search(plain) or _CONTAINER_RE.search(plain) or _GP_RE.search(plain))
    if container_term and _OTHER_USE_RE.search(body):
        # (a clause about site offices, stores or bins speaks of no shipping container)
        container_term = any(_names_container(s) and not _other_use(s) for s in _SENTENCE_RE.split(body) if s)
    weighed = bool(_mass_figures(plain))
    if not (container_term or weighed or _MASS_WORD_RE.search(plain)):
        return False
    if _TABLE_LABEL_RE.match(plain) and len(plain.split()) <= 8 and not weighed:
        return False            # a table's caption, "Table 4-1 Container limits", is read with its rows, not as a requirement
    # a type code is transport ("Each 40HQ ..."); the bare word "container" is not ("Refuse containers ..."), unless it has a mass
    return bool(around_transport or _TRANSPORT_RE.search(_CONTAINER_TERM_RE.sub(" ", plain)) or _CONTAINER_RE.search(plain) or _GP_RE.search(plain)
                or (weighed and (container_term or (in_chapter and _LIMIT_RE.search(plain)))) or (_STRONG_CONTAINER_RE.search(plain) and _LIMIT_RE.search(plain)))


def logistics_clauses(text: str, source: Optional[str] = None, *,
                      not_used: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Every clause of the tender that sets a logistics requirement, with its kinds and what it states.

    ``source``: the tender's file name (a page of a PDF is cited with it).
    ``not_used``: a list that receives the clauses standing under a packing / transport / delivery heading that the reader
    found no use for, with their text - so that a requirement it does not know is still in front of a person. Under a neutral heading
    ("Particular requirements") those that speak of the goods on their way, when another clause of that section is used.
    A clause inherits the context of its headings: "4.2.1 ...A字架竖直放置" needs no 包装 of its own under "4.2 包装要求", and
    an item the words of the line above its list: "(a) each loaded container: 24 t gross" under "Mass limits:" is a limit.
    Beside the limits a clause carries ``limit_for`` (the container types its mass limit is said of; [] for all), ``gear_included`` (a lift
    limit counts the slings), ``max_panels``, ``laid_flat`` and ``load_rules``: the sentences that set a number the plan does not keep, such as panels
    per container or the height of a stillage. A limit on accessories, a gondola or an installing crane is quoted and steers nothing.
    Nothing with a mass or container term in a transport or packing context disappears: a clause (or a sentence of
    one) that the reader cannot place in a kind becomes an "unplaced" clause, which build_checks turns into a row
    for a person that quotes it. So does a mass figure no kind took beside other kinds, and a sentence that turns, lifts
    or limits its meaning in a way the reader does not know: the program may say less than the clause, never something else."""
    from packing_assistant.tools.tender_parse import _LASHING_RE

    found: List[Dict[str, Any]] = []
    # every row of a table shares its caption and header: what they say is read once per table, not once per row
    arounds: Dict[str, Tuple[bool, bool]] = {}
    chapters: Dict[str, bool] = {}
    # a clause under a neutral heading ("Particular requirements", "Schedule of Compliance") is listed when it speaks of the goods on their way
    # and the reader has used another clause of the same section; the rest of the tender (glass, tests, drawings) is nobody's surprise
    left_over: List[Tuple[Any, Dict[str, Any]]] = []
    used: set = set()
    top = ""
    for unit in _clause_units(text, source):
        _checkpoint()
        first = re.match(r"[A-Z]{0,2}\d+|第\d+(?=\.)|第[^条]{1,5}条|[一二三四五六七八九十]+(?=[、（])", unit.get("number") or unit["clause"])
        top = first.group(0) if first else "" if _is_section_line(unit["text"]) else top
        place = (unit.get("section") or "", unit.get("context") or top)
        # a table row is read with its column's unit ("5" under "Max gross mass (t)" is 5 t); the row is quoted as written
        # (long runs of spaces read as one: the patterns below are written for words, not for layout)
        body = _LIST_NO_RE.sub("", re.sub(r"\s{2,}", " ", unit.get("read") or unit["text"]))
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
        # what the line above an item says of it: all of it for a mass limit ("Mass limits:"), its "not" for everything else
        lead = unit.pop("lead", "")
        turning = lead if lead and (_TURN_RE.search(lead) or _LIFT_RE.search(lead)) else ""
        weighing = turning or (lead if lead and not _mass_figures(lead) and (_LIMIT_RE.search(lead) or _SUBJECT_RE.search(lead)) else "")
        near = unit.get("under") or ""
        if near and not weighing and len(near) <= 40 and not _SUBJECT_RE.search(body) and len(_subject_kinds(_SUBJECT_RE.finditer(near)) - {"lift"}) == 1:
            weighing = f"{near}:"                   # "5.4 Stillages" over "5.4.2 Gross weight not more than 2,000 kg each"
        types = _container_types(body, turning)
        if types["named"] or types["sizes"] or types["by_leave"]:
            kinds.append("container_type")
            detail.update(types)
        limits = _mass_limits(body, around, in_chapter, weighing, unit.get("under") or under.split(" / ")[-1])
        if limits["container"]:
            kinds.append("gross_mass")
            bases = list(dict.fromkeys(limits["basis"]))
            detail.update(limits_kg=sorted(set(limits["container"])), basis=bases[0] if len(bases) == 1 else "unstated", limit_for=sorted(limits["for"]))
        if limits["package"]:
            # two figures for one thing: "The hoist has a capacity of 2,000 kg. The load to be lifted shall not exceed 1,600 kg." - the lower one
            lowest: Dict[str, float] = {}
            for word, kg in zip(limits["package_subjects"], limits["package"]):
                lowest[_noun(word)] = min(kg, lowest.get(_noun(word), kg))
            if lowest.get("A-frame") is not None and lowest["A-frame"] == lowest.get("frame"):
                del lowest["frame"]                 # "每个 A 字架 ..., 连同架体": one and the same
            kinds.append("per_package_limit")
            detail.update(package_limits_kg=sorted(set(lowest.values())), package_subjects=list(dict.fromkeys(limits["package_subjects"])),
                          package_pairs=sorted(lowest.items()), gear_included=limits["gear"])
        aside: List[str] = []                       # sentences about a thing the clause does without
        securing = sorted({m.group(0) for m in _LASHING_RE.finditer(body)} | {m.group(0) for m in _SECURING_EXTRA_RE.finditer(body)},
                          key=lambda t: (t.lower(), t))
        # under a packing heading alone, "secured" may be a bond: the word must be one of lashing
        if securing and (own_context or (in_chapter and any(not re.match(r"(?i)secur", t) for t in securing))):
            needless = _needless(body, _LASHING_RE)
            if needless:
                aside += needless
            else:
                kinds.append("securing")
                detail["securing_terms"] = securing
        unmodelled = _handling_terms(body, turning, aside)
        # (an item has the words of the line above it: "Stillages:" over "(i) not more than 4 panels each")
        most, rules = _loading_rules(f"{weighing} {_CLAUSE_NO_RE.sub('', body)}" if weighing and not _mass_figures(weighing) else body)
        if most:
            detail["max_panels"] = most
            unmodelled = [*unmodelled, f"no more than {most} panel{'' if most == 1 else 's'} in each"]
        context = context or bool(limits["package"] or limits["container"])
        if "laid flat" in unmodelled and context:
            detail["laid_flat"] = True
        rules = rules if context else []
        if rules:
            detail["load_rules"] = rules
        if (unmodelled and (context or most)) or rules:
            kinds.append("handling")
            detail["unmodelled"] = unmodelled or [_in_words(rule) for rule in rules]
        if context:
            for kind, pattern in (("crating", _CRATE_RE), ("delivery_sequence", _SEQUENCE_RE)):
                if not pattern.search(body):
                    continue
                needless = _needless(body, pattern)
                if needless:
                    aside += needless
                    continue
                kinds.append(kind)
                if kind == "delivery_sequence":
                    detail["sequence_terms"] = list(dict.fromkeys(re.sub(r"\s+", " ", m.group(0)).lower() for m in _SEQUENCE_RE.finditer(body)))[:6]
        access = _access_terms(body, turning)
        notice = _notice_terms(body)
        floors = _floor_rules(body)
        if floors and "delivery_sequence" not in kinds:
            kinds.append("delivery_sequence")
            detail["sequence_terms"] = []
        if notice or floors:
            # (the sequence statement prints these as what the clause asks for)
            detail["notice_terms"] = [*notice, *floors]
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
            needless = _needless(body, _PLAN_RE)
            if needless:
                aside += needless
            else:
                kinds.append("logistics_plan_submission")
                detail["plan_asked"] = _PLAN_RE.search(body).group(0)
        if limits["dense"]:
            # too many figures in one sentence to read them one by one: the clause goes to a person as a whole
            kinds.append("unplaced")
            detail["dense"] = {"sentences": len(limits["dense"]), "mass_figures": max(n for n, _ in limits["dense"]),
                               "chars": max(c for _, c in limits["dense"])}
        # a mass figure beside another kind is never passed over in silence: "The access road ...; lorries over 10 t ..."
        quoted = list(dict.fromkeys([*limits["unplaced"], *(limits["left"] if kinds else []), *(aside if context else [])]))
        if quoted:
            if "unplaced" not in kinds:
                kinds.append("unplaced")
            detail["unplaced_text"] = " ... ".join(quoted)
        elif not kinds and not unit.get("name_only") and not limits["structural"] and _nobody_took(body, around_transport, in_chapter):
            # "The VGM of each container ... shall not exceed the MGW on the CSC plate": no figure, still a limit
            kinds.append("unplaced")
            detail["unplaced_text"] = unit["text"]
        if limits["written"]:
            detail["limits_written"] = {_kg(kg): written for kg, written in limits["written"].items()}
        if kinds:
            if turning and _LEAD_IN_RE.search(turning):
                # whoever quotes "(a) stack stillages" must not leave out "The Sub-Contractor shall not:"
                unit["text"] = f"{turning} {unit['text']}"
            found.append({**{k: v for k, v in unit.items() if k not in ("depth", "group", "under")}, "kinds": kinds, **detail, "sha256": _sha(unit["text"].encode("utf-8"))})
        elif not_used is not None and not (
                unit.get("lead_in") or unit.get("name_only") or (_is_section_line(unit["text"]) and not _ASKS_RE.search(_title_of(unit["text"])))
                or (_TABLE_LABEL_RE.match(unit["text"]) and len(unit["text"].split()) <= 8)):
            # (an item stands with the line above it: "The Sub-Contractor shall not: (a) deliver on Fridays")
            whole = f"{lead} {unit['text']}" if lead and _LEAD_IN_RE.search(lead) and len(lead) < _LOOK_BACK else unit["text"]
            entry = {"clause": unit["clause"], "cite": unit["cite"], "locator": unit["locator"], "heading": _quote(under, 160), "text": _quote(whole, _QUOTE_CHARS)}
            if in_chapter or _GOODS_ON_THE_WAY_RE.search(whole):
                left_over.append((None if in_chapter else place, entry))
        if kinds:
            used.add(place)
    if not_used is not None:
        not_used += [entry for place, entry in left_over if place is None or place in used]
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
    return code in (clause.get("allowed") or []) or (not _turns_down(clause, code) and (
        code[2:] in (clause.get("allowed") or []) or (code.endswith("GP") and f"{code[:2]} ft" in (clause.get("sizes") or []))))


def _turns_down(clause: Dict[str, Any], code: Optional[str]) -> bool:
    """Whether the clause refuses this type, by its name, its size ("40-foot containers cannot turn into the Site") or its kind (不允许使用高柜) -
    for certain, not in a sentence the program cannot tell."""
    if not code or code in (clause.get("allowed") or []):
        return False
    return any(said in (clause.get("refused") or []) and said not in (clause.get("unclear") or []) for said in (code, f"{code[:2]} ft", code[2:]))


def _ref(clause: Dict[str, Any]) -> str:
    """How a statement names the clause: the tender's own reference ("Clause 4.9", "Clause 4.9(a)", "Part C Clause 12",
    "Table 4-1, row 4.9", "line 3 of itt.md")."""
    return clause.get("cite") or f"Clause {clause['clause']}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _refs(clauses: Sequence[Dict[str, Any]]) -> str:
    cites = list(dict.fromkeys(_ref(c) for c in clauses))
    if cites and all(c.startswith("Clause ") for c in cites):
        return "Clause " + ", ".join(c[len("Clause "):] for c in cites)
    return "; ".join(cites)


def _ref_of(clauses: Sequence[Dict[str, Any]], ident: Optional[str]) -> str:
    return next((_ref(c) for c in clauses if c["clause"] == ident), f"Clause {ident}")


_NOUN = {"cassette": "frame", "cassettes": "frame", "crane": "lift", "cranes": "lift", "lifting": "lift", "lifts": "lift", "hoist": "lift", "hoists": "lift", "swl": "lift",
         "forklift": "lift", "forklifts": "lift", "forklift truck": "lift", "forklift trucks": "lift",
         "塔吊": "lift", "起重": "lift", "吊": "lift", "木箱": "crate", "包装箱": "crate", "铁箱": "crate", "板条箱": "crate", "托盘": "pallet", "每托": "pallet",
         "单托": "pallet", "单件": "piece", "每件": "piece", "构件": "piece",
         "包装件": "package", "每件包装": "package", "单件包装": "package", "每件货物": "package", "单件货物": "package", "板块": "panel", "dolly": "trolley", "dollies": "trolley"}


def _noun(word: str) -> str:
    word = word.lower()
    if word in _NOUN:
        return _NOUN[word]
    if re.match(r"a\s?(?:字[型形]?|[型形])\s?(?:钢|铁)?架|a[-‐–\s]?frame", word):
        return "A-frame"
    if re.search(r"frames?$|架[子体]?$", word):
        return "frame"                  # "steel transport frame", 周转架
    if re.search(r"(?:case|box)(?:e?s)?$", word):
        return "crate"
    if re.search(r"lifted|hoisted", word):
        return "lift"                   # "the load to be lifted"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _quote(text: str, limit: int = 300) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().replace('"', "'")
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def container_decision(clauses: Sequence[Dict[str, Any]], known: Optional[Sequence[str]] = None,
                       requested: Optional[str] = None) -> Dict[str, Any]:
    """Which container type the plan is made for, and why: the type the request names, else the tender's clause,
    else 40HQ by default - said so (the program did not recognise one; that is not "the tender names none").

    A type the planner cannot model, several types, a size with no type ("40 ft containers"), a refused type or one in a
    sentence that also says not / no: no plan, a person chooses. Where one clause names a full type, a size in another
    clause ("the site can receive 40-foot containers") does not undo it: that clause keeps its own row. The clause a person's
    choice is read in - one that offers the type, else one that names it beside a "not" the program could not place - is the
    one the count cites. The planner's own list of types is the only list (pack_ship_solve.known_container_types)."""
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
        beside = next((c for c in others if code in (c.get("unclear") or [])), None) if not same else None
        against = next((c for c in others if _turns_down(c, code)), None)
        beside = None if against else beside
        if same:
            said = (f"; {_ref(same)} names it, but {_ref(against)} refuses it." if against else
                    f"; {_ref(same)} " + ("names the same type." if code in (same.get("allowed") or []) else f"names {code[:2]} ft containers."))
        elif against or beside:
            said = f"; {_ref(against)} refuses it." if against else f"; {_ref(beside)} names it in a sentence that also says not."
        elif others:
            said = (f"; {_refs(others)} {'name' if len(others) > 1 else 'names'} "
                    f"{', '.join(dict.fromkeys(n for c in others for n in (c.get('named') or []) + (c.get('sizes') or [])))}.")
        else:
            said = "; the program did not recognise a container type in the tender."
        return {"type": code, "source": "request", "clause": (same or beside or {}).get("clause"), "tender": tender,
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
    # "高柜" beside "40尺高柜" is the same type, said shorter
    allowed = [code for code in allowed if not (code in _BARE_KINDS and any(a != code and a.endswith(code) for a in allowed))]
    # "40' high cube" in one clause and "each 40' container" in the next is one type, not two; beside a full type only the sizes of a
    # clause that names a type as well are a choice ("20' or 40' HC containers"), not "45-foot containers" of a clause about the gate
    sizes = sorted({size for c in naming if c.get("allowed") or not allowed for size in c.get("sizes") or []} - {f"{code[:2]} ft" for code in allowed})
    refs = ", ".join(c["clause"] for c in naming)
    said = _cap(_refs(naming))
    if len(allowed) == 1 and not sizes:
        code = allowed[0]
        chosen = next(c for c in naming if code in (c.get("allowed") or []))
        clause = chosen["clause"]
        against = next((c for c in naming if _turns_down(c, code)), None)
        if against:
            return {"type": None, "source": "tender_clause", "clause": f"{clause}, {against['clause']}", "named": code,
                    "reason": f"{_cap(_ref(chosen))} names {code}, but {_ref(against)} refuses it. Read both clauses. {_CHOOSE}"}
        if code in _BARE_KINDS and any(k.endswith(code) for k in known):
            return {"type": None, "source": "tender_clause", "clause": clause, "named": code,
                    "reason": f"{_cap(_ref(chosen))} names {code} containers without the size ({' or '.join(k for k in known if k.endswith(code))}). {_CHOOSE}"}
        if code not in known:
            return {"type": None, "source": "tender_clause", "clause": clause, "named": code,
                    "reason": f"{_cap(_ref(chosen))} names {code}; the planner can only model {', '.join(known)}. No plan was made: "
                              "a person plans this container type."}
        return {"type": code, "source": "tender_clause", "clause": clause,
                "reason": f"Container type {code} taken from {_ref(chosen)}."}
    if not allowed and sizes:
        # (what a clause refuses for certain is no choice: "40-foot containers cannot turn into the Site. ... in 20-foot containers.")
        open_ = sorted({code for c in naming for code in c.get("unclear") or []})
        no = sorted({code for c in naming for code in c.get("refused") or []} - set(open_))
        planned = {s: [k for k in known if k.startswith(s[:2])] for s in sizes}
        out_ = f" and refuses {_and(no)}" if no else ""
        if len(sizes) > 1:
            why = f"{said} names {_and(sizes)} containers{out_}. The tender allows more than one container type. {_CHOOSE}"
        else:
            why = (f"{said} names {sizes[0]} containers without the type" + (f" ({' or '.join(planned[sizes[0]])})" if planned[sizes[0]] else "")
                   + f"{out_}. {_CHOOSE}")
        return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(sizes + open_),
                "reason": why}
    if not allowed:
        refused = sorted({code for c in naming for code in c.get("refused") or []})
        if not any(c.get("unclear") for c in naming):
            return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(refused),
                    "reason": f"{said} {'refuse' if len(naming) > 1 else 'refuses'} {', '.join(refused)} containers and no clause names a "
                              f"type to use. Read the clause. {_CHOOSE}"}
        return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(refused),
                "reason": f"{said} names {', '.join(refused)} in a sentence that also says not / no / excluded, or something else the program "
                          f"does not know; the program does not decide whether that allows or excludes it. Read the clause. {_CHOOSE}"}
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


def for_this_type(clause: Dict[str, Any], container_type: Optional[str]) -> bool:
    """Whether a clause's limit per container is said of the planned type. "20GP containers with accessories shall not exceed 12 t"
    is no limit for a 40HQ; a limit that names no type is for all of them (``limit_for``)."""
    said, code = [str(x) for x in clause.get("limit_for") or []], str(container_type or "")
    return not said or not code or any(x == code or (x.endswith(" ft") and x[:2] == code[:2]) for x in said)


def _place(clause: Dict[str, Any]) -> Dict[str, Any]:
    """Where a figure comes from: the clause's number, its name and its fingerprint (two sections can both have a clause 1.2)."""
    return {"clause": clause["clause"], "cite": _ref(clause), **({"clause_sha256": clause["sha256"]} if clause.get("sha256") else {})}


def container_caps(clauses: Sequence[Dict[str, Any]], container_type: str) -> List[Dict[str, Any]]:
    """What one container may carry under the tender's own limits, the lowest first: {"max_cargo_kg", "limit_kg", "cite"}. Limits said of
    this type count, one for each clause. A limit on the loaded container leaves the cargo what the empty container does not
    weigh; so does one that does not say which it means (the stricter reading). Clauses with several figures are left
    to the person who reads them."""
    tare = container_tare_kg(container_type)
    caps = []
    for clause in clauses:
        limits = clause.get("limits_kg") or []
        if "gross_mass" not in clause["kinds"] or len(limits) != 1 or clause.get("dense") or tare is None or not for_this_type(clause, container_type):
            continue
        cargo = limits[0] if clause.get("basis") == "cargo" else limits[0] - tare
        if cargo > 0:
            caps.append({"max_cargo_kg": round(cargo, 1), "limit_kg": limits[0], **_place(clause), "basis": clause.get("basis") or "unstated"})
    return sorted(caps, key=lambda c: c["max_cargo_kg"])


def container_cap(clauses: Sequence[Dict[str, Any]], container_type: str) -> Optional[Dict[str, Any]]:
    """The lowest of them. None: no limit that can be used."""
    return next(iter(container_caps(clauses, container_type)), None)


def plan_within(run_plan: Any, cap: Optional[Dict[str, Any]], packing_options: Optional[Dict[str, Any]], *,
                next_cap: Optional[Dict[str, Any]] = None, without: Sequence[Dict[str, Any]] = (), **call: Any) -> Dict[str, Any]:
    """The loading plan; when its heaviest container is over the tender's limit, the plan with that limit kept instead
    (plan["load_limit"] says so, with the number of containers without it: ``next_cap`` still holds then). Where no such plan is
    found - one panel alone is over the limit - the first plan stays, and the mass statement says that it is over
    (plan["limit_not_kept"]: why).

    ``without``: the clauses with a limit per stillage, crate or lift, or a number of panels in each, and what the planner is told
    when one of them is not there (unit_alternatives). plan["unit_limits"]: those that change the count, with the count without them.
    One figure of the tender can turn 2 containers into 8, and it may have been meant for something else (a pallet of sealant,
    an installation crane): the person must see which clause does it, and what is left when it goes. Tried one by one, because
    the next clause may hold the count where it is."""
    def heaviest(made: Dict[str, Any]) -> float:
        return max((float(c.get("cargo_kg") or 0) for c in made.get("per_container") or []), default=0.0)

    def run(options: Dict[str, Any], limit: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        _checkpoint()
        options = {**options, **({"max_cargo_kg": limit["max_cargo_kg"]} if limit else {})}
        return run_plan(**call, **({"packing_options": options} if options else {}))

    options = dict(packing_options or {})
    plan = run(options)
    if plan.get("can_fit") is not True:
        return plan
    if cap and heaviest(plan) > cap["max_cargo_kg"]:
        kept = run(options, cap)
        if kept.get("can_fit") is True and heaviest(kept) <= cap["max_cargo_kg"]:
            free = run(options, next_cap) if next_cap and heaviest(plan) > next_cap["max_cargo_kg"] else plan
            kept["load_limit"] = {**cap, "containers_without": free.get("containers_used") if free.get("can_fit") is True else None}
            plan = kept
        else:
            # one unit alone is over it, or the containers it takes are more than the program searches
            plan["limit_not_kept"] = "unit" if kept.get("can_fit") is True else "search"
    if without and (plan.get("packaging_model") or {}).get("kind") == "stillage" and not plan["packaging_model"].get("units_over_limit"):
        used, found = plan["containers_used"], []
        for other in [w for w in without if not w.get("together")] + [w for w in without if w.get("together")]:
            if other.get("together") and any(f["containers_without"] < used for f in found):
                break                           # one of them does it alone
            made = run({**options, "panel_stillage": other["option"]}, cap)
            count = made.get("containers_used") if made.get("can_fit") is True else None
            if count is not None and (count < used or (count > used and other.get("raises"))):
                found.append({**{k: v for k, v in other.items() if k != "option"}, "containers_without": count})
        if found:
            plan["unit_limits"] = sorted(found, key=lambda f: f["containers_without"])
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


def list_sample(materials: Sequence[Dict[str, Any]], reading: Optional[Dict[str, Any]] = None, most: int = 4) -> List[Dict[str, Any]]:
    """A few rows of the list as the program read them, to hold against the file: the first two, the one with the most mass and the
    last. A height taken for a thickness, a mass per m2 or the pieces of one floor show there at a glance, and nowhere else."""
    from packing_assistant.tools.pack_ship_solve import _first_written, _weight_cell, cell_text

    numbers = list((reading or {}).get("rows") or [])
    rows = []
    for i, m in enumerate(materials or []):
        qty = _weight_cell(_first_written(m, "quantity", "数量", "qty"))
        kg, total = (_weight_cell(_first_written(m, *names)) for names in (("weight_kg", "单重_kg"), ("total_weight_kg", "总重_kg")))
        kg = total / qty if not kg and total and qty else kg
        size = [_weight_cell(m.get(k)) for k in ("length_mm", "width_mm", "height_mm")]
        if not qty or not kg or not all(size):
            continue
        rows.append({"row": numbers[i] if i < len(numbers) else None, "mark": cell_text(m.get("id") or m.get("name") or ""), "quantity": qty,
                     "size_mm": sorted((float(x) for x in size), reverse=True), "weight_kg": round(float(kg), 1), "at": i, "mass": kg * qty})
    if not rows:
        return []
    chosen = {r["at"] for r in [*rows[:2], max(rows, key=lambda r: r["mass"]), rows[-1]]}
    return [{k: v for k, v in r.items() if k not in ("at", "mass")} for r in rows if r["at"] in chosen][:most]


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
                           + r"(?!\s+(?:shall|must|may|should|will|is\s+to|are\s+to)\s+(?:weigh|exceed|contain|hold|carry|be\s+(?:heavier|loaded|stack|open|more|over|plac)))"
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
    # the clause that says so first: "packed in crates" before "every crate shall be marked"
    return sorted(out, key=lambda c: not _IN_CRATES_RE.search(c["text"]))


#: a loaded stillage without a limit in the tender (tools/stillage.py)
_ASSUMED_UNIT_KG = 2500.0
_FRAME_NOUNS = ("stillage", "A-frame", "frame", "rack", "cage", "trolley")
_CRATE_NOUNS = ("crate", "case", "box")


def _panels_travel_in(clauses: Sequence[Dict[str, Any]]) -> Tuple[str, List[Dict[str, Any]]]:
    """("crate" or "stillage", the clauses that ask for it)."""
    asking = [c for c in clauses if asks_for_stillages(c.get("unmodelled") or [])]
    named_frames = any(not _is_quote(t) and re.search(r"stillages|A-frames|racks|steel frames", t) for c in asking for t in c["unmodelled"])
    crates = [] if named_frames else crates_wanted(clauses)
    return ("crate", asking or crates[:1]) if crates else ("stillage", asking)


def _unit_limits(clauses: Sequence[Dict[str, Any]], holder: str) -> List[Tuple[float, Dict[str, Any], bool]]:
    """(kg, clause, whether it is said of what the panels stand in) for every limit that steers the packing of the panels. Never a
    limit per panel. A limit per crate is no limit of the stillages when the tender has one for those ("brackets in timber crates of not
    more than 1,000 kg"). A crane that lifts 10 t gives nobody a stillage of 7.5 t: a limit per lift or package only lowers what is assumed."""
    own, other = (_CRATE_NOUNS, _FRAME_NOUNS) if holder == "crate" else (_FRAME_NOUNS, _CRATE_NOUNS)
    pairs = [(noun, kg, c) for c in clauses for noun, kg in c.get("package_pairs") or [] if noun not in _ONE_PANEL]
    if any(noun in own for noun, _, _ in pairs):
        pairs = [p for p in pairs if p[0] not in other]
    return [(kg, c, noun in (*own, *other)) for noun, kg, c in pairs if noun in (*own, *other) or kg <= _ASSUMED_UNIT_KG]


def stillage_option(clauses: Sequence[Dict[str, Any]], panels_per_stillage: Optional[int] = None, holder: str = "") -> Dict[str, Any]:
    """What the planner is told about stillages: ``packing_options["panel_stillage"]``. Large flat panels travel standing up,
    in steel frames or in timber crates, so that is how they are planned: also when the tender says nothing about the packing, and
    also when it asks for crates (``holder``: only the word is another one). The program's plain crates with one or two panels in
    each gave 46 containers where 14 are enough, and then a marking clause that says "crate" decided the count. Goods that are no
    flat panels go into plain crates either way. The mass limit is the tender's own limit per stillage, crate, package or lift (the
    lowest one, _unit_limits)."""
    word, asking = _panels_travel_in(clauses)
    limits = _unit_limits(clauses, holder or word)
    limit, clause, _ = min(limits, key=lambda item: item[0]) if limits else (None, None, None)
    counts = [c for c in clauses if c.get("max_panels")]
    fewest = min(counts, key=lambda c: c["max_panels"], default=None)
    source = [_ref(clause)] if clause else [_refs(asking)] if asking else []
    if fewest and _ref(fewest) not in source:
        source.append(_ref(fewest))
    if panels_per_stillage is not None:
        source.append(f"{panels_per_stillage} panels per stillage, given by a person")
    if not source:
        source.append("the tender does not say how the panels are packed")
    return {"max_gross_kg": limit, "panels_per_stillage": panels_per_stillage, "holder": holder or word,
            **({"max_panels": fewest["max_panels"]} if fewest else {}), "source": "; ".join(source)}


def unit_alternatives(clauses: Sequence[Dict[str, Any]], panels_per_stillage: Optional[int] = None, most: int = 4) -> List[Dict[str, Any]]:
    """The clauses that steer how many panels stand in one stillage or crate, each with what the planner is told when that clause is
    not there; at the end all of them together. The strictest first, at most ``most``: each is one more plan."""
    holder = _panels_travel_in(clauses)[0]
    limits = _unit_limits(clauses, holder)
    steering = []
    for clause in clauses:
        mine = [(kg, own) for kg, c, own in limits if c is clause]
        if not mine and not clause.get("max_panels"):
            continue
        kg, own = min(mine) if mine else (None, False)
        steering.append({**_place(clause), **({"limit_kg": kg} if kg else {}), **({"max_panels": clause["max_panels"]} if clause.get("max_panels") else {}),
                         **({"raises": True} if kg and own and kg > _ASSUMED_UNIT_KG else {}),
                         "option": stillage_option([c for c in clauses if c is not clause], panels_per_stillage, holder)})
    steering.sort(key=lambda w: (w.get("limit_kg") or _ASSUMED_UNIT_KG, w.get("max_panels") or 99))
    steering = steering[:most]
    if len(steering) > 1:
        names = [w["cite"] for w in steering]
        gone = {(w["clause"], w.get("clause_sha256")) for w in steering}
        left = [c for c in clauses if (c["clause"], c.get("sha256")) not in gone]
        steering.append({"cite": _cap(_refs([{"clause": w["clause"], "cite": w["cite"]} for w in steering])) if all(n.startswith("Clause ") for n in names) else "; ".join(names),
                         "clause": ", ".join(str(w["clause"]) for w in steering), "together": [{k: v for k, v in w.items() if k != "option"} for w in steering],
                         "option": stillage_option(left, panels_per_stillage, holder)})
    return steering


def unit_word(model: Optional[Dict[str, Any]]) -> str:
    """What the panels of this plan stand in: "stillage", or "crate"."""
    return str((model or {}).get("holder") or "stillage") if (model or {}).get("kind") == "stillage" else "crate"


def _kg(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.1f}".rstrip("0").rstrip(".") if number != int(number) else f"{int(number):,}"


def _packed(plan: Dict[str, Any]) -> Dict[str, Any]:
    """The number of stillages and, apart from them, of crates: a list with brackets has both."""
    model = plan.get("packaging_model") or {}
    if model.get("kind") == "stillage" and model.get("units") and unit_word(model) == "stillage":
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
        return f"{_kg(most)} kg for each empty {unit_word(model)}"
    return f"{_kg(least)} to {_kg(most)} kg for each empty {unit_word(model)}" + (f" ({_kg(total)} kg in all)" if total else "")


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
    like a list, rows with a mark or a quantity that were not planned. A floor heading, a note, a signature line and a row with
    quantity 0 hold no goods: nothing is missing without them. Assumed: "no quantity column: 1 piece per row"."""
    from packing_assistant.tools.pack_ship_solve import cell_text

    read = reading or {}
    out = [f"sheet {cell_text(s.get('name'))} ({s.get('rows')} rows) was not read" for s in read.get("sheets_not_read") or []
           if s.get("looks_like_list")]
    rows = missing_rows(read)
    if rows:
        shown = "; ".join(f"row {r.get('row')}" + (f" {cell_text(r['mark'])}" if r.get("mark") else "") + (f" ({r['why']})" if r.get("why") else "")
                          for r in rows[:limit])
        out.append(f"{len(rows)} row{'s are' if len(rows) > 1 else ' is'} not in the plan: {shown}" + ("; ..." if len(rows) > limit else ""))
    return out, [str(a.get("text")).rstrip(".") for a in read.get("assumptions") or [] if a.get("text")]


def unit_limit_words(bound: Dict[str, Any], unit: str) -> str:
    """"no stillage above 1,200 kg, at most 3 panels in each"."""
    most = bound.get("max_panels")
    return ", ".join(p for p in (f"no {unit} above {_kg(bound['limit_kg'])} kg" if bound.get("limit_kg") else "",
                                 f"at most {most} panel{'' if most == 1 else 's'} in each" + ("" if bound.get("limit_kg") else f" {unit}") if most else "") if p)


def _wants_flat(clause: Dict[str, Any]) -> bool:
    """Whether the clause asks for the panels to travel lying flat: the planner only knows them standing."""
    said = clause.get("unmodelled") or []
    return bool(clause.get("laid_flat")) or ("laid flat" in said and "upright transport" not in said)


def missing_rows(reading: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows of the list that were not used and may be goods (the reader says of each what it is: ``kind``)."""
    return [r for r in (reading or {}).get("rows_not_used") or [] if isinstance(r, dict) and r.get("kind") in (None, "", "other")]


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
    # what the planner packed the panels in: they stand upright in stillages or, when the tender wants them, in crates (``stands``);
    # goods that are no flat panels are in plain crates
    unit, stands = unit_word(model), model.get("kind") == "stillage"
    packed = f"{unit}s and crates" if unit == "stillage" and model.get("crates") else f"{unit}s"
    # a clause that wants the panels lying flat: the planner only knows them standing, and no figure of its plan answers this tender
    flat = [c for c in clauses if stands and _wants_flat(c)]
    flat_why = f"{_refs(flat)} asks for the panels to lie flat, and the program only plans them standing upright: a person plans this one" if flat else ""
    usable = fits and not flat
    unit_kg, unit_sure = heaviest_unit(plan if usable else None, totals)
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
        turned_down = {str(x) for x in clause.get("refused") or []} - {str(x) for x in clause.get("unclear") or []}
        if turned_down:
            figures["not_accepted"] = ", ".join(sorted(turned_down))
        if solved and ctype and (ctype in turned_down or f"{ctype[:2]} ft" in turned_down):
            figures["refuses"] = ctype              # a person chose what the clause rules out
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
            why = (f"{_cap(_ref(clause))} {'refuses ' + ctype if figures.get('refuses') else 'names ' + named}; the plan was made in {ctype}"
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
        if model.get("panels_per_unit") and stands:
            figures["panels_per_unit"] = model["panels_per_unit"]
        if not fits:
            # the number the search stopped at is no container count: it is not printed as one
            figures.pop("containers_used")
            figures["stopped_at"] = search.get("stopped_at") or n
        read = (plan.get("parse") or {}).get("reading") or {}
        left_out, assumed = list_caveats(read)
        weighed = "gross" if read.get("weight_basis") == "gross" else "net"         # "G.W. (kg)" is no net weight in the reply either
        if weighed == "gross":
            figures["weight_basis"] = weighed
        where = f"{_cap(_ref(count_clause))}: t" if count_clause else "T"
        if flat:
            # the plan stands the panels upright: none of its figures answers a clause that wants them lying flat
            for key in ("containers_used", "stillages", "crates", "panels_per_unit"):
                figures.pop(key, None)
            figures["reason"] = "laid_flat"
            checks.append(_check("containers_used", count_clause, "gap",
                                 _placeholder("the packing designer", f"number of containers for the {cons.get('pieces_in')} items ({_kg(cons.get('kg_in'))} kg {weighed}) of "
                                              f"panel list {panel_list}: {flat_why}. No count is stated"), figures, "the tender wants the panels lying flat", True))
        elif not fits:
            # crates are left out of the containers: no count is stated, only why
            text = _placeholder("logistics", f"number of containers for the {cons.get('pieces_in')} items "
                                             f"({_kg(cons.get('kg_in'))} kg {weighed}) of panel list {panel_list}: {no_fit_why}. "
                                             "No count is stated until then")
            checks.append(_check("containers_used", count_clause, "gap", text, figures, "the plan is not complete", True))
        else:
            text = (f"{where}he loading plan places the {cons.get('pieces_in')} items ({_kg(cons.get('kg_in'))} kg {weighed}) of panel list "
                    f"{panel_list} in {n} x {ctype} container{'' if n == 1 else 's'}; every piece and kilogram "
                    + ("the program read" if left_out else "on the list")
                    + f" is in it ({cons.get('pieces_in')} pieces on the list, {cons.get('pieces_out')} in the plan).")
            if model.get("text"):
                text += f" {_cap(str(model['text']).strip().rstrip('.'))}."
            elif cons.get("pieces_in") and cons.get("pieces_in") == plan.get("n_boxes") and plan["n_boxes"] > (n or 0):
                text += " The plan puts each panel in a crate of its own; stillages that hold several panels usually need fewer containers."
            for bound in plan.get("unit_limits") or []:
                many = "s" if bound.get("together") else ""
                said = "; ".join(unit_limit_words(w, unit) for w in bound.get("together") or [bound])
                text += (f" {_cap(str(bound['cite']))} make{'' if many else 's'} the count {'higher' if bound['containers_without'] < (n or 0) else 'lower'} ({said}); without "
                         f"{'them' if many else 'it'}, {bound['containers_without']} would be {'enough' if bound['containers_without'] < (n or 0) else 'needed'}. "
                         f"Check that the clause{many} mean{'' if many else 's'} the loaded {unit}s.")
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
                crated = crates_wanted(clauses) if stands and unit == "crate" else []
                upright = bool(crated) or any(asks_for_stillages(c.get("unmodelled") or []) for c in handling)
                if stands and not upright:
                    # no clause asks for it: that the panels stand in frames is a choice, and it decides the count
                    figures["packaging_open"] = True
                    text += " " + _placeholder("the packing designer", "no clause says how the panels are packed, so the program stands them in stillages, the "
                                               "usual way for large flat panels. Confirm that, and the stillage (size, own mass, panels per stillage), before "
                                               "the count is used")
                    status, note = "partial", "the planner's own stillage; no clause asks for it"
                elif crated and not unmodelled_packing:
                    text += " " + _placeholder("the packing designer", f"{_ref(crated[0])} speaks of crates. The panels are planned "
                                               "standing upright in crates of the program's own size: confirm the crate (size, own mass, panels per crate) before "
                                               "the count is used")
                    status, note = "partial", f"the planner's own crate, not a design for {_ref(crated[0])}"
                    figures["reason"] = "packaging"
                elif not stands and not unmodelled_packing:
                    text += " " + _placeholder("the packing designer", f"these goods are planned in the program's own simple crates ({plan.get('n_boxes')} crates, "
                                               f"listed in {PLAN_FILE}); confirm the packing before the count is used")
                    status, note = "partial", "the planner's own crates"
                    figures["reason"] = "packaging"
                if unmodelled_packing:
                    refs = _refs(handling)
                    if stands and not upright:
                        text += " " + _placeholder("the packing designer", f"confirm what {refs} asks for ({', '.join(stillage_words)}); it is not modelled")
                    elif stands:
                        text += " " + _placeholder("the packing designer", f"confirm the {unit} (size, own mass, panels per {unit}) and what "
                                                   f"else {refs} asks for ({', '.join(stillage_words)}) before the count is used - the "
                                                   f"{unit} is the planner's assumption")
                    else:
                        text += (f" The count rests on the planner's own crate model ({plan.get('n_boxes')} crates, {len(types)} crate "
                                 f"type{'s' if len(types) != 1 else ''}, listed in {PLAN_FILE}); "
                                 + _placeholder("logistics", f"re-confirm the count once the packaging of {refs} "
                                                             f"({', '.join(stillage_words)}) is sized - it is not modelled"))
                    status, note = "partial", (f"the planner's own {unit}, not a design for {refs}" if stands else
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
                rules = [c for c in clauses if c.get("load_rules")]
                if rules:
                    # a number for one container or one stillage that the plan does not keep: named beside the count, never passed over
                    figures["load_rules"] = [{**_place(c), "text": _quote(" ".join(s if re.search(r"[.;:!?。；：！？]\s*$", s) else s + ("。" if re.search(r"[一-鿿]\s*$", s) else ".")
                                                                                       for s in c["load_rules"]), 240)} for c in rules]
                    text += " " + _placeholder("logistics", "the program did not use this in the plan, check the count against it: "
                                               + "; ".join(f"{_ref(c)}: \"{_quote(' '.join(c['load_rules']), 240)}\"" for c in rules[:4])
                                               + (f"; and {len(rules) - 4} more" if len(rules) > 4 else ""))
                    status, note = ("partial", "a loading rule of the tender is not in the plan") if status == "covered" else (status, note)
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
        if not usable or not per:
            why = no_plan_why if not solved else flat_why or no_fit_why or "the plan has no per-container figures"
            checks.append(_check("gross_mass", clause, "human_required",
                                 _placeholder("logistics", f"gross mass per container ({_ref(clause)}). {why}"),
                                 {"limit_kg": limits[0] if len(limits) == 1 else limits}, why, True))
            continue
        mass = heaviest_container(per, ctype)
        heaviest = {"container_no": mass["heaviest_container_no"]}
        cargo, tare, gross = mass["max_cargo_kg"], mass["container_tare_kg"], mass["max_gross_kg"]
        figures = {"limit_kg": limits[0] if len(limits) == 1 else limits, "limit_basis": basis, **mass}
        if not for_this_type(clause, ctype):
            said = ", ".join(str(x) for x in clause["limit_for"])
            checks.append(_check("gross_mass", clause, "covered",
                                 f"{_cap(_ref(clause))} limits {said} containers to {' / '.join(_kg(x) for x in limits)} kg. The plan uses {ctype} containers "
                                 "and none of those, so this limit does not come into it.",
                                 {"limit_kg": figures["limit_kg"], "limit_for": said, "container_type": ctype, "reason": "other_type"},
                                 "a limit for another container type", False))
            continue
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
        if unmodelled_packing or stands:
            refs = _refs(handling)
            if stands:
                # the frames are in the figure, with a mass the planner assumed
                text += " " + _placeholder("logistics", f"the plan counts {_tare_words(model)}, which is "
                                                        "an assumption, and no dunnage; confirm both against the "
                                                        f"{_kg(margin)} kg margin before the VGM is signed")
                note = f"within the limit by the plan's figures; the mass of the empty {unit}s is assumed"
            else:
                text += " " + _placeholder("logistics", f"the mass of the packaging of {refs} and of dunnage is not included; confirm it fits "
                                                        f"within the {_kg(margin)} kg margin before the VGM is signed")
                note = f"within the limit by the plan's figures; packaging mass of {refs} not modelled"
            checks.append(_check("gross_mass", clause, "partial", text, figures, note, False))
        else:
            text += " Dunnage and lashing material are not included; the shipper's signed VGM governs."
            checks.append(_check("gross_mass", clause, "covered", text, figures, "per-container figure within the limit", False))

    if not any(for_this_type(c, ctype if fits else None) for c in by_kind["gross_mass"]):
        # no container mass limit read: said so, never silence (a limit worded otherwise is also in an unplaced row)
        figures: Dict[str, Any] = {"limit_kg": None}
        known_gross = ""
        if usable and per:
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
        crate_kg = model.get("heaviest_crate_kg") if stands else None
        # "brackets in crates of not more than 1,000 kg" beside a limit per stillage: it is about the plain crates of the plan, or about none
        others = _CRATE_NOUNS if unit == "stillage" else _FRAME_NOUNS
        own_given = any(noun not in others and noun in (*_CRATE_NOUNS, *_FRAME_NOUNS) for c in clauses for noun, _kg_ in c.get("package_pairs") or [])

        def heaviest_of(noun: str) -> Tuple[Optional[float], str]:
            if stands and noun in others and own_given:
                return (crate_kg, "crate") if crate_kg and unit == "stillage" else (None, unit)
            if not crate_kg or not unit_kg or noun in ("stillage", "A-frame", "frame", "rack", "cage", "trolley"):
                return unit_kg, unit
            if unit == "crate":
                return max(crate_kg, unit_kg), unit
            return (crate_kg, "crate") if noun == "crate" or crate_kg > unit_kg else (unit_kg, unit)

        about, about_word = max((heaviest_of(noun) for noun, _kg_ in pairs if noun not in _ONE_PANEL), key=lambda h: h[0] or 0, default=(unit_kg, unit))
        figures.update(heaviest_unit_kg=about, heaviest_unit=about_word if about else None)
        over = []
        if panel_kg:
            over += [f"the heaviest panel alone ({_kg(panel_kg)} kg) is over the {_kg(kg)} kg per {noun}" for noun, kg in pairs if panel_kg > kg]
        if unit_kg and unit_sure != "at most" and not over:
            over += [f"the heaviest {heaviest_of(noun)[1]} of the plan ({'at least ' if unit_sure else ''}{_kg(heaviest_of(noun)[0])} kg) is over the {_kg(kg)} kg per {noun}"
                     for noun, kg in pairs if noun not in _ONE_PANEL and (heaviest_of(noun)[0] or 0) > kg]
        known = [f"the heaviest panel on the list weighs {_kg(panel_kg)} kg"] if panel_kg else []
        if about:
            known.append(f"the heaviest {about_word} of the plan weighs {unit_sure + ' ' if unit_sure else ''}{_kg(about)} kg "
                         f"(the planner's own {about_word}, not a design)")
        lifted = [kg for noun, kg in pairs if noun == "lift"]
        if lifted and about and not over:
            # "including the lifting gear": 36 kg are not enough for slings and a spreader beam
            figures["left_for_gear_kg"] = round(min(lifted) - about, 1)
            known.append(f"slings, spreader and hook are not in that figure, and {_kg(figures['left_for_gear_kg'])} kg are left for them")
        checks.append(_check("per_package_limit", clause, "gap" if over else "human_required",
                             _placeholder("the packing designer",
                                          f"{_ref(clause)} limits each {subject} to {' / '.join(_kg(x) + ' kg' for x in limits)}. "
                                          f"That is a limit per {subject}, not per container: it is not compared with any "
                                          "container's gross mass. "
                                          + (_cap("; ".join(over)) + ". " if over else "")
                                          + (_cap(" and ".join(known)) + ". " if known and not over else "")
                                          + f"A person checks each {subject} against the limit"),
                             figures, "over the limit" if over else "per-package limit; a person checks it", True))

    broken = [c for c in checks if c["kind"] == "per_package_limit" and c["status"] == "gap"]
    for count in [c for c in checks if c["kind"] == "containers_used" and broken and usable]:
        # "no stillage above 700 kg" with stillages of 775 kg: the count changes when the limit is kept
        count["figures"]["reason"] = "over_limit"
        count.update(status="human_required", placeholder=True, note="the plan is over a limit per stillage, crate or lift",
                     text=count["text"] + " " + _placeholder("the packing designer", f"this count is over the limit of {', '.join(str(c['cite']) for c in broken)}; "
                                                             "it changes once the limit is kept"))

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
        frame = next((re.sub(r"s(?=$| \()", "", w) for w in clause.get("unmodelled") or []
                      if not w.startswith('"') and re.search(r"stillages|A-frames|racks|steel frames", w)), "")
        if stands:
            why = (f"The plan stands the panels upright in {unit}s of its own size, which is an assumption and not a design; nothing stands on "
                   "top of them. Protection of the panels is not checked")
        else:
            why = ("Not modelled: " + (f"the planner has no {frame} size, tare or capacity, and " if frame else "the planner ")
                   + "does not model upright, no-stacking or protection rules")
        figures, status, note = {"asks_for": words}, "human_required", "not modelled"
        most, held = clause.get("max_panels"), model.get("panels_per_unit") if usable and stands else None       # (in a plain crate it counts brackets)
        if most and held:
            figures.update(max_panels=most, panels_per_unit=held)
            why += f". The plan puts at most {held} in each"
            if held > most:
                status, note = "gap", f"more panels in one {unit} than the clause allows"
        if stands and _wants_flat(clause):
            status, note = "gap", "the plan stands the panels upright"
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
        gross = heaviest_container(per, ctype)["max_gross_kg"] if vehicle and usable and per else None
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
        if usable:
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
            why = no_plan_why if not solved else flat_why or no_fit_why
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
                                                       "program could not tell what this clause asks of the packing or the containers; "
                                                       "a person reads it and says whether it limits the plan"),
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


def _another_project(previous: Dict[str, Any], current: Dict[str, Any]) -> bool:
    """Whether the earlier run was about something else: neither file is the same and the two tenders share less than half of their
    clauses. Compared all the same, the second client's reply said "take out of your reply" what the first client had asked for."""
    old, new = previous.get("inputs") or {}, current.get("inputs") or {}
    if previous.get("schema") != SCHEMA or any((old.get(role) or {}).get("sha256") == (new.get(role) or {}).get("sha256") for role in ("tender", "panel_list")):
        return False
    said = [{_without_number(c.get("text")) for part in ("clauses", "clauses_not_used") for c in r.get(part) or [] if isinstance(c, dict)} for r in (previous, current)]
    fewer = min(len(x) for x in said)
    return not fewer or 2 * len(said[0] & said[1]) < fewer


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
        if "other_type" in ((old.get("figures") or {}).get("reason"), (new.get("figures") or {}).get("reason")):
            # "20GP containers shall not exceed 20 t" holds no figure of a 40HQ plan: only the limit itself can have moved
            changed.append({"id": new["id"], "key": key, "previous_id": old.get("id"), "figures": {k: v for k, v in diffs.items() if k in ("limit_kg", "limit_for")},
                            "clause_changed": old.get("clause_sha256") != new.get("clause_sha256"), "status": [old.get("status"), new.get("status")]})
            continue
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
    "rows": "{} rows", "stopped_at": "the search stopped at {} containers", "panels_per_unit": "up to {} panels in each",
    "max_panels": "at most {} allowed",
    "stillages": "{} stillages", "heaviest_panel_kg": "heaviest panel {} kg", "heaviest_unit_kg": "heaviest packed unit about {} kg",
    "heaviest_unit": "it is a {}",
    "not_accepted": "not accepted: {}", "limit_for": "limit for {}", "left_for_gear_kg": "{} kg left for the lifting gear", "weight_basis": "{} weight in the list",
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
_NOT_PRINTED = ("loads", "reason", "packaging_open", "load_rules", "weight_basis", "refuses")


def counted(words: str, value: Any) -> str:
    """"{} crates" for one crate is "{} crate"."""
    return re.sub(r"^(\{\} (?:container|piece|crate|stillage|row))s\b", r"\1", words) if value == 1 and value is not True else words


def _figure_text(figures: Dict[str, Any]) -> str:
    parts = []
    for k, v in figures.items():
        if v in (None, "", [], {}) or k in _NOT_PRINTED:
            continue
        text = _figure_value(k, v)
        label = "{} kg gross" if k == "cargo_net_kg" and figures.get("weight_basis") == "gross" else _FIGURE_LABEL.get(k, k.replace("_", " ") + " {}")
        parts.append(text if k == "can_fit" else counted(label, v).format(text))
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
        options = {"panel_stillage": stillage,
                   **({"no_stacking": True} if any("no stacking" in (c.get("unmodelled") or []) for c in clauses) else {}),
                   "keep_upright": True}
        caps = container_caps(clauses, decision["type"])
        plan = plan_within(run_plan, caps[0] if caps else None, options, next_cap=caps[1] if len(caps) > 1 else None,
                           without=unit_alternatives(clauses, panels_per_stillage), file_path=str(table), container_type=decision["type"], lang="en")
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
        "panel_list_sample": list_sample(listed.get("materials") or [], reading),
        "stillage_request": stillage,
        "plan": ({**{k: plan.get(k) for k in ("container_type", "containers_used", "n0", "can_fit", "n_boxes", "utilization",
                                             "weight_utilization", "mid50", "per_container", "conservation", "structure")},
                  **{k: plan[k] for k in ("estimate_containers", "packaging_model", "search", "load_limit", "limit_not_kept", "unit_limits") if k in plan}}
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
    if previous and _another_project(previous, record):
        record["earlier_run_not_used"] = {role: ((previous.get("inputs") or {}).get(role) or {}).get("name") for role in ("tender", "panel_list")}
        previous, exports = None, ()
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
                 "unread_columns_digest", "weight_basis")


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
        unit = unit_word(plan.get("packaging_model"))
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
