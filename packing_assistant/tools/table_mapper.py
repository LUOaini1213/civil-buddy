"""通用材料表 → MaterialTableIR / materials[]。

任意 Excel/CSV/字典行：中英列名同义词 + 单位归一 → 标准 materials 字段。
行业无关；钢材仅为 profile 提示之一。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

PathLike = Union[str, Path]

# 标准字段 → 同义词（小写匹配）
COLUMN_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "id": ("id", "编号", "行号", "line_id", "row_id", "line_no", "no", "序号"),
    "name": (
        "name",
        "名称",
        "品名",
        "货物名称",
        "货名",
        "item",
        "item description",
        "product",
        "description",
        "desc",
        "sku_name",
        "物料名称",
        "品名规格",
        "article",
        "article_name",
        "货品名称",
        "商品名称",
    ),
    "quantity": (
        "quantity",
        "数量",
        "件数",
        "箱数",
        "qty",
        "qty.",
        "q'ty",
        "count",
        "pcs",
        "pc",
        "件",
        "装箱数",
    ),
    "length_mm": (
        "length_mm",
        "length",
        "len",
        "l",
        "长",
        "长度",
        "外长",
        "length_cm",
        "length_m",
        "length(m)",
        "length (m)",
        "l_mm",
        "l_cm",
        "l_m",
        "长度_m",
        "长度_mm",
        "长(mm)",
        "长(m)",
        "长mm",
        "长m",
    ),
    "width_mm": (
        "width_mm",
        "width",
        "w",
        "宽",
        "宽度",
        "外宽",
        "width_cm",
        "width_m",
        "width(cm)",
        "width (cm)",
        "w_mm",
        "w_cm",
        "宽度_mm",
        "宽(mm)",
        "宽mm",
    ),
    "height_mm": (
        "height_mm",
        "height",
        "h",
        "高",
        "高度",
        "外高",
        "height_cm",
        "height_m",
        "height(mm)",
        "height (mm)",
        "h_mm",
        "h_cm",
        "高度_mm",
        "高(mm)",
        "高mm",
        "厚",
        "厚度",
    ),
    "weight_kg": (
        "weight_kg",
        "weight",
        "单重",
        "重量",
        "毛重",
        "净重",
        "gross_weight",
        "gross_kg",
        "net_weight",
        "net weight(kg)",
        "net weight (kg)",
        "kg",
        "unit_weight",
        "单重kg",
        "单重(kg)",
        "weight_t",
        "单重t",
        "吨",
    ),
    "total_weight_kg": (
        "total_weight_kg",
        "total_weight",
        "总重",
        "合计重量",
        "total_kg",
        "gross_total",
        "总重kg",
        "总重(kg)",
        "total_t",
    ),
    "part_no": (
        "part_no",
        "part",
        "件号",
        "料号",
        "图号",
        "sku",
        "sku code",
        "item_no",
        "item_code",
        "drawing_no",
        "物料编码",
    ),
    "category": ("category", "类别", "类型", "品类", "type", "class", "分类"),
    "spec": ("spec", "规格", "型号", "model", "规格型号"),
    "note": ("note", "备注", "说明", "remark", "remarks", "comments", "comment"),
}

CATEGORY_ALIASES: Dict[str, str] = {
    "carton": "carton",
    "纸箱": "carton",
    "纸盒": "carton",
    "box": "carton",
    "crate": "crate",
    "木箱": "crate",
    "铁架": "crate",
    "铁笼": "crate",
    "long_item": "long_item",
    "超长件": "long_item",
    "长材": "long_item",
    "管材": "long_item",
    "型材": "long_item",
    "pallet": "pallet",
    "托盘": "pallet",
    "bulk_bag": "bulk_bag",
    "吨袋": "bulk_bag",
    "集装袋": "bulk_bag",
    "fragile": "fragile",
    "易碎": "fragile",
    "玻璃": "fragile",
    "liquid_unit": "liquid_unit",
    "液体": "liquid_unit",
    "generic": "generic",
    "普通件": "generic",
    "重件": "generic",
}


#: a text longer than this is no header, no number and no size: a cell can hold 32,000 characters, and the patterns below
#: would search them for minutes
_LONG_TEXT = 300


def _plain_header(h: Any) -> str:
    """The header as whole words are looked for in it: full-width signs in ASCII, "Q’ty" -> "qty", "Panel(s)" ->
    "panels", lower case, single spaces. The signs for inch and foot stay."""
    s = re.sub("[″”“]", '"', str(h if h is not None else "")[:_LONG_TEXT])
    s = unicodedata.normalize("NFKC", re.sub("[′’‘`´]", "'", s)).lower()
    s = re.sub(r"(?<=[a-z])'(?=[a-z])", "", s)
    s = re.sub(r"(?<=[a-z])\((e?s)\)", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def _norm_header(h: Any) -> str:
    return _plain_header(h).replace(" ", "")


# 模糊匹配规则：(子串, 标准字段, 分数)，按顺序命中第一条。
# 分数用来解决一张表里多个表头抢同一个字段的情况；毛重与净重、整块板与玻璃或木箱之间谁优先，见 _rank。
_FUZZY_RULES: Tuple[Tuple[str, str, int], ...] = (
    # 合并尺寸列要排在长/宽/高之前，否则「尺寸(长x宽x高)」会被当成长度列
    ("lxwxh", "__dims__", 95),
    ("l*w*h", "__dims__", 95),
    ("l/w/h", "__dims__", 95),
    ("l×w×h", "__dims__", 95),
    # 「长宽高(mm)」此前命中下面的「长」规则，整格 "1200*400*300" 被 _to_float 抹掉
    # 分隔符读成长度 1200400300 mm——不是缺数，是一个看起来像数的错数。
    ("长宽高", "__dims__", 95),
    ("dimension", "__dims__", 90),
    ("尺寸", "__dims__", 90),
    ("measurement", "__dims__", 88),
    ("size", "__dims__", 84),
    ("g.w", "weight_kg", 88),
    ("gross", "weight_kg", 86),
    ("毛重", "weight_kg", 86),
    ("n.w", "weight_kg", 82),
    ("net", "weight_kg", 80),
    ("净重", "weight_kg", 80),
    ("description", "name", 85),
    ("品名", "name", 85),
    ("goods", "name", 84),
    ("commodity", "name", 84),
    ("货物", "name", 84),
    ("名称", "name", 83),
    ("length", "length_mm", 80),
    ("width", "width_mm", 80),
    ("breadth", "width_mm", 80),
    ("height", "height_mm", 80),
    ("weight", "weight_kg", 78),
    ("长", "length_mm", 75),
    ("宽", "width_mm", 75),
    ("高", "height_mm", 75),
)


# 出口装箱单最常见的尺寸表头其实是单字母加单位：「L (mm)」「W(cm)」「H/mm」「Len.」。
# 同义词表只收了裸的 l / w / h 和 l_mm 这类下划线写法，模糊规则又按子串匹配
# length / width / height，于是这几种写法一个都对不上——三列尺寸全丢，行以
# 0×0×0 进引擎。单字母不能放进子串规则（任何表头都含字母 l），所以用整词正则。
_SHORT_DIM_RE = re.compile(
    r"^(l|w|h|b|len|wid|ht|hgt)\.?"
    r"(?:[(\[/_\-]?(?:mm|cm|m|毫米|厘米|米)|[(\[/_\-](?:in|inch|inches|ft|feet|英寸|英尺)|[(\[]?[\"'])?"
    r"[)\]]?\.?$"
)
# 「Meas. (CBM)」「体积(m3)」是体积列，「Unit of Measurement」是计量单位列，都不是长宽高。
_VOLUME_HEADER_RE = re.compile(r"cbm|m3|m³|volume|体积|立方|unitof|uom|单位")
BREADTH = "__breadth__"          # "B" beside H and T: the width, when no other column gives it
_SHORT_DIM_FIELDS = {
    "l": "length_mm", "len": "length_mm",
    "w": "width_mm", "wid": "width_mm",
    "h": "height_mm", "ht": "height_mm", "hgt": "height_mm",
    "b": BREADTH,
}


# Panel and steel schedules abbreviate: "Unit Wt (kg)", "Total Wt (t)", "Mass (kg)", "Depth (mm)", "Thk", "Panel Mark".
# They are matched as whole words (brackets dropped), after the substring rules. Checked before those rules, because they
# read them wrong rather than not at all: a header that counts pieces ("Net Qty" is no net weight), a total weight ("Total
# Weight (kg)" and 总毛重 were read as the weight of one piece, i.e. qty times too heavy) and several sizes in one cell
# ("Width x Height (mm)" was read as a width, and its cell "1500 x 4200" as 15,004,200 mm).
_WORD_SPLIT = re.compile(r"[^a-z0-9]+")
_WEIGHT_WORDS = {"wt", "mass", "weight", "wgt", "wght", "gw", "nw"}
_WEIGHT_UNIT_WORDS = {"kg", "kgs", "tonne", "tonnes", "ton", "tons", "mt", "lb", "lbs", "pounds"}
_LENGTH_UNIT_WORDS = {"mm", "cm", "m", "in", "inch", "inches", "ft", "feet"}
_THIRD_DIM_WORDS = {"depth", "thk", "thickness", "thick", "thck"}
# "Glass thickness", "Thk (coating)": the thickness of a layer is not the depth of the panel
_LAYER_WORDS = {"glass", "pane", "coating", "film", "sheet", "plate", "wall", "insulation", "gasket", "aluminium", "aluminum", "steel"}
_MARK_WORDS = {"mark", "ref"}
_MARK_PARTS = {"panel", "unit", "mark", "ref", "no", "id", "tag", "item"}
# "Panel ID", "Panel No.", "Panel Ref", "Module Code", "Panel": the factory's own column for the panel mark
_PIECE_WORDS = {"panel", "unit", "module", "element", "piece", "member"}
_MARK_KINDS = {"id", "no", "number", "num", "ref", "reference", "mark", "code", "tag"}
_JOINED_MARKS = {"panelid", "panelno", "panelref", "panelmark", "panelcode", "panelnumber"}
# a header that only counts the lines of the list; a column of real panel marks beside it is the better name
_SERIAL_KEYS = {"no", "no.", "序号", "行号", "line_no", "row_id", "line_id"}
PAIR_PREFIX = "__pair:"
THIRD_DIM = "__third__"
THICKNESS = "__thickness__"      # a Chinese 厚 column: see _place_thickness
# a force or a load per area is not a mass: "Self-load (kN)", "Wt (kN/m2)" stay unread and go to a person
_FORCE_UNIT_RE = re.compile(r"[(\[/\s](?:k?n|kn/m2?|kpa|n/mm2?)[)\]\s]|[(\[/\s](?:k?n)$")
#: a figure in kg that is not the mass of a piece: "Volumetric weight", "Weight limit", 限重
_NOT_A_MASS_RE = re.compile(r"volum|chargeable|capacity|(?<![a-z])(?:swl|wll|limit|class|max(?:imum)?\s+(?:load|gross))(?![a-z])|限重|承重|载重|荷载|体积重")
#: what else can be gross or net: "Gross area (m2)", "Net price", "Gross length (mm)"
_OTHER_MEASURE_RE = re.compile(r"(?<![a-z])(?:width|breadth|height|length|depth|thick(?:ness)?|thk|sizes?|dims?|dimensions?|areas?|volumes?|vol|cbm|m2|m3|sqm|sq\.?\s*m|sqft|prices?|costs?|"
                               r"rates?|amounts?|values?|profits?|margin|sales|mm|cm)(?![a-z])|[宽高长厚价]|面积|体积|金额")
#: the name _named_columns gives to a column without a header, or with one that another column has already: never read
_PLACED_RE = re.compile(r"\(column [A-Z]{1,3}\)$|^column [A-Z]{1,3}, no header$")


def _header_words(raw: Any) -> List[str]:
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", _plain_header(raw))
    return [w for w in _WORD_SPLIT.split(s) if w]


def _bracket_words(raw: Any) -> List[str]:
    return [w for part in re.findall(r"\(([^)]*)\)|\[([^\]]*)\]", _plain_header(raw)) for w in _WORD_SPLIT.split(" ".join(part)) if w]


# ---- several sizes in one cell: "L x W x H", "Panel size (W x H) mm", "宽×高×厚", "长宽高" --------------------------------
_SIZE_SIGN = {"l": "l", "len": "l", "length": "l", "w": "w", "wid": "w", "width": "w", "b": "w", "breadth": "w",
              "h": "h", "ht": "h", "hgt": "h", "height": "h", "d": "t", "dp": "t", "depth": "t", "t": "t", "th": "t", "thk": "t",
              "thick": "t", "thickness": "t", "长": "l", "长度": "l", "宽": "w", "宽度": "w", "高": "h", "高度": "h", "厚": "t", "厚度": "t",
              "深": "t", "深度": "t"}
_SIGN_RE = "(?:" + "|".join(sorted(_SIZE_SIGN, key=len, reverse=True)) + ")"
_SIZE_JOIN_RE = r"\s*(?:\((?:mm|cm|m|in|ft)\))?\s*(?:[x×*✕]|by\b|乘)\s*"
_SIZE_SIGNS_RE = re.compile(rf"(?<![a-z\d]){_SIGN_RE}(?:{_SIZE_JOIN_RE}{_SIGN_RE}){{1,2}}(?![a-z\d])|(?<![a-z\d]){_SIGN_RE}(?:\s*/\s*{_SIGN_RE}){{2}}(?![a-z\d])"
                            r"|[长宽高厚深]{2,3}(?!比)")
_SIGN_FIELD = {"l": "length_mm", "w": "width_mm", "h": "height_mm"}


def _size_signs(raw: Any) -> Tuple[str, ...]:
    """The sizes that a header says stand in one cell, in its order: "Panel size (W x H x D) mm" -> ("w", "h", "t"),
    "宽×高" -> ("w", "h"). Empty when it says none, or one twice."""
    m = _SIZE_SIGNS_RE.search(_plain_header(raw))
    if not m:
        return ()
    signs = tuple(_SIZE_SIGN[s] for s in re.findall(_SIGN_RE, re.sub(r"\([^)]*\)", " ", m.group(0))))
    return signs if len(signs) in (2, 3) and len(set(signs)) == len(signs) else ()


# ---- whose size or weight it is --------------------------------------------------------------------------------------
# With "Glass width | Glass height | Panel width | Panel height" the glass was planned: the first header of a field won.
# The size and the weight of a part or of the packaging are not the panel's, whatever stands first in the list.
_PART_RE = re.compile(r"(?<![a-z])(?:glass|glazing|panes?|igus?|dgus?|lites?|frames?|framing|sash(?:es)?|openings?|apertures?|brackets?|anchors?|infills?|"
                      r"visions?|daylight|dlo|sight\s*lines?|alumini?um|alum?|steel|stones?|granite|marble|profiles?|extrusions?|sealants?|gaskets?|insulation)(?![a-z])|"
                      r"见光|可视|玻璃|洞口|窗洞|门洞|开洞|开孔|预留|框|型材|铝材|钢材|石材|龙骨|支座|埋件|配件")
_PACK_RE = re.compile(r"(?<![a-z])(?:crat(?:e|es|ed|ing)|box(?:es)?|cartons?|ctns?|cases?|pallets?|packages?|packaging|packing|packed|pkgs?|bundles?|"
                      r"stillages?|racks?|containers?|tare)(?![a-z])|箱|包装|托盘|钢架|铁架|周转架|皮重")
_OWN_RE = re.compile(r"(?<![a-z])(?:panels?|units?|modules?|elements?)(?![a-z])|板块|单元|构件")
#: a size that leaves something of the panel out: it gives way to a plain "Width", and counts when there is no other
_LESS_RE = re.compile(r"(?<![a-z])(?:net|clear|cut(?:ting)?|visible|inner|inside|internal)(?![a-z])|净|下料|内(?=[宽高长径])")
_OUTER_RE = re.compile(r"(?<![a-z])(?:overall|outer|outside|external|finished|o/?a)(?![a-z])|外形|外廓|整体|成品|外框|总(?=[长宽高厚])")
_MEASURE_AT_RE = re.compile(r"(?<![a-z])(?:sizes?|dims?|dimensions?|measurements?|width|breadth|height|length|depth|thick(?:ness)?|thk|weights?|wt|wgt|mass|"
                            r"g\.?/?w|n\.?/?w|kgs?|gross|net|[wlhdtb])(?![a-z])|尺寸|规格|[宽高长厚深重]")
_INCLUDES_RE = re.compile(r"(?<![a-z])(?:incl|including|inc|with|plus)(?![a-z])\.?[^)]*|含[^)]*")


def _owner(raw: Any) -> str:
    """"own" for the size or weight of the panel itself ("Panel width", "Unit Wt", "Overall depth"), "part" for a part of
    it or the hole it goes in, "pack" for its packaging, "" when the header does not say. The noun nearest before the
    measure decides: "Glass panel width" is the panel's, "Panel glass width" the glass's; "Weight incl. glass" is all."""
    low = _INCLUDES_RE.sub(" ", _plain_header(raw)).replace("shadow box", " ")
    outer = bool(_OUTER_RE.search(low))
    low = re.sub(r"(?<![a-z])(?:overall|outer|outside|external)\s+frame(?![a-z])|外框", " ", low)
    nouns = sorted((m.start(), kind) for kind, rx in (("part", _PART_RE), ("pack", _PACK_RE), ("own", _OWN_RE)) for m in rx.finditer(low))
    if not nouns:
        return "own" if outer else ""
    measure = _MEASURE_AT_RE.search(low)
    before = [kind for at, kind in nouns if measure and at < measure.start()]
    return before[-1] if before else nouns[0][1]


# ---- one piece or the whole row, gross or net ------------------------------------------------------------------------
_TOTAL_WORDS = {"total", "ttl", "tot", "line", "row"}     # "Total Wt", "Tot. Wt", "Line Wt": the weight of all pieces of the row
_PER_PIECE_RE = re.compile(r"(?:(?<![a-z])per\s*|/\s*|(?<![a-z])each\s+)(?:pcs?|pieces?|panels?|units?|ea|each|nos?|sets?|modules?|elements?|件|块|樘|个|套|板|片)(?![a-z])"
                           r"|(?<![a-z0-9])(?:one|1|an?|every|single)\s+(?:pcs?|pieces?|panels?|pnls?|units?|nos?|sets?|modules?|elements?)(?![a-z])"
                           r"|(?<![a-z])(?:each|single)(?![a-z])|单[件块个樘板片套]|每[件块个樘套片板]")
_ONE_PIECE_RE = re.compile(_PER_PIECE_RE.pattern + r"|(?<![a-z])(?:unit|piece|panel|module|element)(?![a-z])|单重|单元重|[板块件]重|板块重|构件重")
_CN_WHOLE_ROW_RE = re.compile(r"总|合计|小计|共计|行重")
#: the header says it of all pieces in so many words: "Qty x Unit Wt", "Weight of all panels", "Row Wt", 单重×数量, 本行重量
_SAYS_ROW_RE = re.compile(r"(?<![a-z])(?:qty|quantity|nos|pcs|pieces)\.?\s*[x×*]|[x×*]\s*(?:qty|quantity|nos|pcs|pieces)(?![a-z])|(?<![a-z])(?:of|for)\s+(?:all|the\s+(?:row|line|lot|type))(?![a-z])|"
                          r"(?<![a-z])all\s+(?:panels|pieces|units|pcs)(?![a-z])|(?:(?<![a-z])per\s*|/\s*)(?:type|row|line)(?![a-z])|(?<![a-z])(?:row|line)(?![a-z])|"
                          r"(?:单重|重量|单件重)[^)]*[x×*]\s*[数件]|[数件]量?\s*[x×*]\s*(?:单重|重量)|[本整每]行|全部|合重|共重")
#: a total, and a word for one panel: the total of its parts, or of all panels of the row ("Total panel weight", 板块总重)
_TOTAL_OF_PANEL_RE = re.compile(r"(?<![a-z])(?:panel|unit|module|element)(?![a-z])|(?:板块?|单元板?块?|构件)总")
_GROSS_RE = re.compile(r"gross|(?<![a-z])g\s*[./]?\s*w(?![a-z])|毛重")
_NET_RE = re.compile(r"(?<![a-z])nett?(?![a-z])|netw|(?<![a-z])n\s*[./]?\s*w(?![a-z])|净重")
_MEASURED_RE = re.compile(r"(?<![a-z])(?:actual|measured|weighed|scale)(?![a-z])|实际|实重|过磅|称重")
_ESTIMATE_RE = re.compile(r"theor|estim|(?<![a-z])(?:est|approx|calc|calculated|design|nominal)(?![a-z])|理论|估|约|设计")


def _total_weight_header(raw: Any) -> bool:
    low, words = _plain_header(raw), set(_header_words(raw))
    if _PER_PIECE_RE.search(low):
        return False                # "Total weight per panel (kg)" is the weight of one piece
    weighs = bool(_WEIGHT_WORDS & words) or bool(_GROSS_RE.search(low) or _NET_RE.search(low))
    if (weighs or re.search(r"重", low)) and _SAYS_ROW_RE.search(low):
        return True
    return bool(_TOTAL_WORDS & words) and weighs or bool(re.search(r"总[^)]*重|(?:合计|小计|共计|累计)[^)]*重|重量?(?:合计|小计|总计)|行重|^(?:共计|总计|合计|小计)\s*\((?:kgs?|t|吨|公斤)\)", low))


def _total_of_one(raw: Any) -> bool:
    """"Total panel weight (kg)", "Total Wt of Unit", 板块总重: a total, and one panel. The figures say which (_settle_total_of_one)."""
    low = _plain_header(raw)
    return _total_weight_header(raw) and not _SAYS_ROW_RE.search(low) and bool(_TOTAL_OF_PANEL_RE.search(_INCLUDES_RE.sub(" ", low)))


def _weight_says(raw: Any) -> str:
    """"one" when the header says the weight of one piece, "row" when it says the weight of all pieces of the row, else ""."""
    low = _plain_header(raw)
    if _total_weight_header(raw):
        return "row"
    if low in ("weight_kg", "weight_t"):
        return "one"                # the program's own list format
    if _ONE_PIECE_RE.search(low):
        return "one"
    return "row" if _TOTAL_WORDS & set(_header_words(raw)) or _CN_WHOLE_ROW_RE.search(low) else ""


def _weight_kind(raw: Any) -> int:
    """Gross goes before a weight that does not say, a measured one before an estimate, net comes last: what is loaded is
    the gross weight. The spelling decides nothing ("Net weight (kg)" won once, because it is a known name word by word)."""
    low = _plain_header(raw)
    kind = 4 if _GROSS_RE.search(low) else -4 if _NET_RE.search(low) else 0
    return kind + (1 if _MEASURED_RE.search(low) else -1 if _ESTIMATE_RE.search(low) else 0)


# A weight per area, length or volume is not the weight of a piece: "Weight (kg/m2)", "kg/m", "每平方米重量", "面重(kg/㎡)".
_PER_SIZE_RE = re.compile(
    r"(?:kgs?|lbs?|t|g|公斤|千克|吨|weight|wt|mass|重量?)\.?\s*[)\]]?\s*[/.]\s*(?:\(\s*)?(?:m|lm|rm|sqm|sq\.?\s*m|ft|sq\.?\s*ft|sqft|平米|平方米?|延米|米)(?:\^?-?[23](?!\d))?(?![a-z])"
    r"|(?<![a-z])per\s*(?:unit\s+)?(?:m[23]?|lm|sqm|sq\.?\s*m|metre|meter|square|ft2?|foot|area|length)(?![a-z])|/\s*(?:unit\s+)?area(?![a-z])|kg\s*\.?m\s*\^?-?2(?!\d)"
    r"|(?<![a-z])(?:area|areal|surface|specific)\s+(?:weight|wt|mass)(?![a-z])|每(?:平|立方|延)?米|每平方|平米重|平方米?重|(?<![平厘毫分])米重|延米重|单位面积|面重|面密度|psf", re.I)


def _per_size_weight(raw: Any) -> bool:
    return bool(_PER_SIZE_RE.search(_plain_header(raw)))


# ---- what a header counts --------------------------------------------------------------------------------------------
# "Quantity (pcs)", "Total Nos", "Nos Reqd", "EA", "Panel Count" were not known, so every row was 1 piece and a plan was
# made all the same; and of two quantity columns the first was taken ("Qty per floor" before "Total qty"). A header says
# two things here: that it counts pieces, and which ones.
_COUNT_WORDS = {"qty", "qnty", "qtty", "qties", "quantity", "quantities", "quant", "pcs", "pces", "pieces", "nos", "sets", "ea", "count"}
#: a count or something else ("Units" over "mm", "Panels" over marks): the cells decide, see _settle_quantity
_OPEN_COUNT_WORDS = {"panels", "units", "modules", "elements", "members"}
_OPEN_PACK_WORDS = {"crates", "cartons", "ctns", "cases", "boxes", "pallets", "plts", "packages", "pkgs", "bundles", "stillages", "racks"}
_COUNT_UNITS = {"pcs", "pc", "pces", "pieces", "nos", "ea", "sets", "panels", "units", "modules"}
_COUNTED_RE = re.compile(r"(?<![a-z])(?:panels?|pcs|pieces?|units?|items?|modules?|elements?|members?|sets?)(?![a-z])")
#: words that make the header something else than a number of pieces - the second set only without "qty" beside them
#: ("Qty rev B" counts) - and units a quantity can be measured in
_NOT_A_COUNT = {"weight", "wt", "wgt", "mass", "length", "width", "breadth", "height", "depth", "thk", "thick", "thickness", "size", "sizes", "dimension",
                "dimensions", "area", "price", "cost", "rate", "value", "volume"}
_NAMES_THINGS = {"mark", "marks", "ref", "refs", "tag", "tags", "code", "dwg", "drawing", "drawings", "id", "ids", "rev", "date", "description", "name", "names",
                 "type", "load"}
_MEASURED_IN = {"kg", "kgs", "t", "tonne", "tonnes", "ton", "tons", "lb", "lbs", "m", "m2", "m3", "sqm", "sqft", "cbm", "lm", "rm", "mm", "cm"}
#: "Crate Nos", "Item Nos": the numbers of these things, not how many there are
_NUMBERED = {"crate", "box", "carton", "package", "case", "pallet", "item", "serial", "lot", "batch", "job", "po", "sheet", "page", "grid", "truck", "container",
             "phone", "invoice", "floor", "level", "axis"}
_FLOOR_WORDS = {"floor", "floors", "level", "levels", "storey", "storeys", "story", "stories", "zone", "zones", "tower", "towers", "block", "blocks"}
#: a pair, a dozen or a set of two is no piece: "Qty (pairs)", 数量(对)
_IN_PAIRS_RE = re.compile(r"(?<![a-z])(?:pairs?|prs|doz(?:ens?)?)(?![a-z])|(?<![a-z])(?:sets?|packs?|bundles?)\s+of\s+\d|\(\s*[对双副打]\s*\)|^[对双副]数?$")
#: "Per Floor", "Total per floor", 每层: the pieces of one floor, although no word for a quantity stands there
_ONLY_PER_RE = re.compile(r"(?:total\s+|nos?\.?\s+)?(?:per|each)\s+(?:typ(?:ical|\.)?\s*)?(?:floor|flr|level|lvl|storey|tower|block|crate|stillage|box|case|pallet)|[每单](?:层|栋|箱|架|托)|标准层")
_CN_COUNT_RE = re.compile(r"数量|数目|[件块片樘套张个枚只支根扇榀箱托包柜架捆]数|^总数|^(?:总|合计|共计|小计)?[件块片樘套张个扇]$")
_COUNT_KINDS: Tuple[Tuple[str, Any], ...] = (
    ("per", re.compile(r"(?:(?<![a-z])per\s*|/\s*|(?<![a-z])each\s+|(?<![a-z])(?:for|of|in|on)\s+(?:one|a|1|each|every|a\s+single)\s+|(?<![a-z0-9])(?:one|1|single)\s+|每)(?:typ(?:ical|\.)?\s*)?"
                       r"(?:(?:floor|level|lvl|storey|story|flr|crate|box|carton|ctn|case|"
                       r"pallet|package|pkg|stillage|rack|a[\s-]?frame|bundle|panel|module|frame|container|truck|trip|zone|tower|building|block|bay|set)(?![a-z])|层|箱|架|托|包|柜|车|套|单元|板块|樘|栋|区)"
                       r"|(?<![a-z])per\s*unit(?![a-z])|(?<![a-z])typ(?:ical|\.|(?![a-z]))|[单一](?:层|栋|幢|座|塔)|标准层")),
    ("part", re.compile(r"(?<![a-z])(?:glass|panes?|igus?|brackets?|anchors?|bolts?|screws?|gaskets?|hinges?|handles?)(?![a-z])|玻璃|型材|铝板|石材|五金|配件|螺|支座|埋件|胶条|角码")),
    ("pack", re.compile(r"(?<![a-z])(?:crates?|box(?:es)?|cartons?|ctns?|cases?|packages?|pkgs?|pallets?|plts?|bundles?|stillages?|racks?|frames?|containers?|"
                        r"trucks?|trips?|trailers?)(?![a-z])|箱|包装|柜|架|托|捆|车")),
    ("level", re.compile(r"(?<![a-z])(?:l|lvl|lv|level|fl|flr|floor|storey|zone|tower|block|blk|phase|stage|bay|b|t)\s*[-.#]?\s*\d+[a-z]?(?![a-z0-9])"
                         r"|(?<![a-z0-9])\d+\s*/?\s*f(?![a-z])|(?<![a-z])(?:tower|block|zone|phase)\s+[a-z](?![a-z])|(?<![a-z])(?:east|west|north|south|roof|podium|basement)(?![a-z])"
                         r"|\d+\s*(?:层|楼|区|栋|段|批)|[东南西北]\S{0,2}立面|[a-z甲乙丙丁]\s*(?:区|栋|座|段)|屋面|裙楼|塔楼")),
    ("rest", re.compile(r"(?<![a-z])(?:balance|bal|remaining|remain|remainder|rest|outstanding|pending|backlog|undelivered|previous(?:ly)?|prev|cumulative|cum|to\s*date|"
                        r"installed|received|stock|spares?|extra|reserve|rejected|damaged|missing)(?![a-z])|余|剩|未[发到装交]|欠|库存|结存|备用|备件|损耗|已[装到交]|累计|前期|上期")),
    ("ship", re.compile(r"(?<![a-z])(?:ship|shipped|shipping|shipments?|deliver|delivery|deliveries|delivered|dispatch(?:ed)?|despatch(?:ed)?|loaded|batch|lot|this|current|"
                        r"sent|released?|packed|invoiced?)(?![a-z])|本[次批车柜]|[发出送到交]货|实发|已发|装[车柜]|出厂")),
    ("order", re.compile(r"(?<![a-z])(?:orders?|ordered|contract|po|boq|tender|planned|design|required|reqd|req|needed)(?![a-z])|订单|订货|合同|设计|需求|需用|计划|应[发供]|采购|图纸")),
    ("total", re.compile(r"total|ttl|overall|(?<![a-z])(?:grand|sum|tot)(?![a-z])|总|合计|共计|汇总")),
    ("own", re.compile(r"(?<![a-z])(?:panels?|units?|modules?|elements?)(?![a-z])|板块|单元|构件")),
)
#: which of several quantity columns the headers alone would take; _settle_quantity looks at the cells as well
_COUNT_RANK = {"total": 5, "own": 4, "plain": 3, "order": 2, "ship": 2, "rest": 2, "level": 2, "some": 2, "per": 1, "pack": 0, "part": 0}
#: words that add nothing to "quantity"; any other one ("Qty LH", "Qty rev B", 左数量) makes it the quantity of something
_COUNT_FILL = {"no", "nr", "num", "number", "numbers", "of", "the", "in", "total", "ttl", "off", "count", "item", "items", "pc", "per"} | _OPEN_COUNT_WORDS | {"panel", "unit", "module"}
_CN_COUNT_FILL_RE = re.compile(r"数量|数目|[件块片樘套张个枚只支根扇榀]数?|数|总|合计|共计|板|幕墙|单元|构件|[的()（）\s:/.]")


@lru_cache(maxsize=4096)
def _count_header(raw: str) -> Optional[Tuple[str, bool]]:
    """(which pieces the header counts, whether its words alone settle that it counts), or None: "Total Qty" ->
    ("total", True), "Qty per floor" -> ("per", True), "Order Quantity" -> ("order", True), "Units" -> ("own", False)."""
    low = _INCLUDES_RE.sub(" ", _plain_header(raw))
    if not low or "%" in low or _QTY_TEXT.fullmatch(low):       # "4 pcs" is a cell, not a header
        return None
    words, inside = set(_header_words(low)) - ({"date"} if "to date" in low else set()), set(_bracket_words(low))
    named = bool(re.search(r"qty|quantity|q ty", low))
    if _ONLY_PER_RE.fullmatch(re.sub(r"\s*\((?:nos?|pcs|件|块|樘)\)", "", low).strip()):
        return "per", True
    if _IN_PAIRS_RE.search(low) or words & _NOT_A_COUNT or words & _NAMES_THINGS and not named or (words | inside) & _MEASURED_IN or re.search(r"单位|价|金额|面积|体积|重|平方|平米|吨|公斤|(?<!厘)米", low):
        return None
    bare = re.sub(r"\([^)]*\)|\[[^\]]*\]|[\s:.*]+", "", low)
    of = re.search(r"(?<![a-z])(?:nos?|nr|num|numbers?|count|qty|quantity)\.?\s*of\s+(.+)", low)
    counted = words & _COUNT_WORDS
    if _synonyms().get(_norm_header(raw)) == "quantity":
        sure = True
    elif of:                            # "No. of panels", "No. of crates"; "No. of floors" counts no pieces
        if not (_COUNTED_RE.search(of.group(1)) or any(rx.search(of.group(1)) for kind, rx in _COUNT_KINDS if kind in ("part", "pack"))):
            return None
        sure = True
    elif (counted == {"nos"} and words & _NUMBERED or counted == {"count"} and words & _FLOOR_WORDS) and not _COUNT_KINDS[0][1].search(low):
        return None                     # "Crate Nos", "Floor count"; "Nos/floor" counts
    elif counted == {"nos"} and words & {"panel", "unit", "module"}:
        sure = False                    # "Panel Nos": the marks, or how many
    elif counted or named or words >= {"no", "off"}:
        sure = True
    elif re.search(r"[\u4e00-\u9fff]", low) and (_CN_COUNT_RE.search(bare) or re.search(r"总|合计|共计", bare) and re.search(r"\([件块片樘套张个]\)", low)):
        sure = True
    elif words & {"total", "ttl"} and words & _OPEN_COUNT_WORDS:
        sure = True                     # "Total panels"
    elif inside & _COUNT_UNITS and not words & (_NUMBERED | {"mark", "description", "name", "type"}):
        sure = True                     # "Total (nos)", "Panels (nos)", "L5 (pcs)"
    elif words & _OPEN_COUNT_WORDS and len(words) <= 3 and "no" not in words or words & _OPEN_PACK_WORDS and len(words) <= 2 and "no" not in words:
        sure = False
    else:
        return None
    kind = next((kind for kind, rx in _COUNT_KINDS if rx.search(low)), "plain")
    if kind == "plain" and (((words | inside) - _COUNT_WORDS - _COUNT_UNITS - _COUNT_FILL and not re.search(r"[a-z](?:qty|quantity)|(?:qty|quantity)[a-z]", low))
                            or re.search(r"[\u4e00-\u9fff]", _CN_COUNT_FILL_RE.sub("", low))):
        kind = "some"                   # "Qty LH" and "Qty RH", "Qty" and "Qty rev B": not the same pieces, or not the same state
    return kind, sure


# Chinese headers, matched with the unit and the brackets taken off ("重量（吨）" -> 重量, "单重/t" -> 单重); the unit is
# then read from the header as written. Checked only for a header that nothing else maps.
_CN_UNIT_TAIL_RE = re.compile(r"(?:[/_\-]?(?:mm|cm|m|in|ft|kgs?|lbs?|t|公吨|吨|公斤|千克|磅|毫米|厘米|公分|米|英寸|英尺|件|块|樘|个|pcs))+$")
_CN_WEIGHT_RE = re.compile(r"^(?:单[件块个樘板元片套只支]?|每[件块个樘套片板]|(?:幕墙|单元)?板块?|单元板?件?|构件|组件|[件块片]|自|毛|净|理论|实际|估算|约)*重量?$")
_CN_MARK_RE = re.compile(r"(?:编号|件号|板号|标号|代号)$|^(?:板块|构件|单元|单元板|单元件|组件)(?:号|码|编码)?$")
#: numbers of something else than the piece ("项目编号", "图纸编号", "箱号"): never the panel mark
_CN_NOT_MARK_RE = re.compile(r"项目|工程|合同|图纸|图号|招标|投标|订单|批次|箱|柜|架|楼|层|区|轴|车|厂家|供应商|材料|玻璃|型材|模具|文件|编制")
#: levels and perimeters hold the characters 高 / 长 and are no size of the piece
_CN_NOT_SIZE_RE = re.compile(r"标高|层高|周长|限高|净高|高区|高层|高宽比|长细比")
#: the thickness of the whole panel. "玻璃厚度" and "面板厚度" are not in it: the glass or the sheet is not the panel
_CN_THICKNESS_RE = re.compile(r"^(?:板块?|总|单元(?:板块?|件)?|构件|外|整体|成品|幕墙|折边)?(?:厚度?|深度?|进深)$")


def _bare_cn_header(raw: Any) -> str:
    """"重量（吨）" -> 重量, "厚(mm)" -> 厚, "板块 编号" -> 板块编号. Empty when no Chinese is left."""
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]|【[^】]*】", "", _plain_header(raw))
    s = re.sub(r"[\s:.*]+", "", s)
    if len(s) > 1:
        s = _CN_UNIT_TAIL_RE.sub("", s) or s
    return s if re.search(r"[\u4e00-\u9fff]", s) else ""


def _is_cn_thickness(raw: Any) -> bool:
    """厚, 厚度(mm), 总厚, 厚T: the thickness of the whole panel."""
    s = _bare_cn_header(raw)
    return bool(s) and bool(_CN_THICKNESS_RE.match(s) or _CN_THICKNESS_RE.match(re.sub(r"(?:thickness|depth|thk|[dt])$", "", s)))


def _cn_field(raw: Any) -> Optional[Tuple[str, int]]:
    s = _bare_cn_header(raw)
    if not s:
        return None
    if _is_cn_thickness(raw):
        return THICKNESS, 74
    bare = re.sub(r"(?<=[\u4e00-\u9fff])[a-z]{1,2}$", "", s)        # 单重G, 单重U.W.
    if _CN_WEIGHT_RE.match(bare):
        return "weight_kg", 78
    if _CN_MARK_RE.search(s) and not _CN_NOT_MARK_RE.search(s):
        return "id", 101
    return None


def _schedule_word_field(raw: Any) -> Optional[Tuple[str, int]]:
    """Whole-word rules for a header nothing else mapped."""
    words, inside = _header_words(raw), set(_bracket_words(raw))
    ws = set(words)
    if _WEIGHT_WORDS & ws or words[:2] in (["g", "w"], ["n", "w"]) or words == ["u", "w"] and _WEIGHT_UNIT_WORDS & inside:           # "U.W. (kg)"
        return ("total_weight_kg", 76) if _TOTAL_WORDS & ws and not _PER_PIECE_RE.search(_plain_header(raw)) else ("weight_kg", 74)
    # "KG/PC", "KGS", "Total kg", "Unit (kg)", "Each (t)": the unit alone says that it is a weight
    said = ws - _WEIGHT_UNIT_WORDS
    if (_WEIGHT_UNIT_WORDS & ws or (_WEIGHT_UNIT_WORDS | {"t"}) & inside) and said <= _TOTAL_WORDS | _PIECE_WORDS | {
            "each", "ea", "per", "pc", "pcs", "set", "nos", "gross", "net", "in", "w"}:           # "Unit W (kg)"
        return ("total_weight_kg", 74) if _TOTAL_WORDS & ws else ("weight_kg", 72)
    if not words:
        return None
    plain = [w for w in words if w not in _LENGTH_UNIT_WORDS]
    if _THIRD_DIM_WORDS & ws and not _LAYER_WORDS & ws and (
            len(plain) <= 2 or set(plain) <= _THIRD_DIM_WORDS | _PIECE_WORDS | {"overall", "total", "outer", "max", "nominal", "of", "the", "system"}):
        return THIRD_DIM, 73 if "depth" in ws else 72
    if words[0] in ("d", "t") and set(words[1:]) <= _LENGTH_UNIT_WORDS and not re.search(r"[\u4e00-\u9fff]", str(raw)):
        # "D (mm)" / "T" next to W and H; build_column_map uses it only for the one size the other headers leave over.
        # A depth goes before a thickness: "D (mm)" beside "Thk (mm)" is the panel, the other one may be its glass
        return THIRD_DIM, 73 if words[0] == "d" else 71
    if words == ["panel"] or (len(words) == 1 and words[0] in _JOINED_MARKS) or (
            _PIECE_WORDS & ws and _MARK_KINDS & ws and ws <= _PIECE_WORDS | _MARK_KINDS):
        return "id", 101
    if words == ["panel", "name"]:
        return "name", 74
    if _MARK_WORDS & ws and ws <= _MARK_PARTS:
        return "id", 101
    return None


@lru_cache(maxsize=1)
def _synonyms() -> Dict[str, str]:
    return {_norm_header(s): std for std, syns in COLUMN_SYNONYMS.items() for s in syns}


_UNIT_WORD = (r"(?:mm|cm|m|kgs?|t|mt|tons?|tonnes?|lbs?|pounds?|in|inch(?:es)?|ft|feet|(?:milli|centi)?met(?:re|er)s?|毫米|厘米|公分|米|公斤|千克|公吨|吨|磅|英寸|英尺)")
_COUNT_UNIT_WORD = r"(?:nos?|pcs?|ea|each|sets?|件|块|樘|个|套|片)"


def _is_statement(raw: Any) -> bool:
    """"Total Qty: 8" or "Goods: unitised panels" in a title block says a value; "Weight: kg", "Size: W x H" is a header."""
    before, colon, after = _plain_header(raw).partition(":")
    after = after.strip()
    if not colon or not after or len(before) < 2 or before.count("(") != before.count(")"):
        return False
    return not (_size_signs(after) or re.fullmatch(rf"\(?(?:{_UNIT_WORD}|{_COUNT_UNIT_WORD})\.?\)?", after))


_SIZE_FIELDS = ("length_mm", "width_mm", "height_mm", "__dims__", THIRD_DIM, THICKNESS, BREADTH)


#: "Overall W (mm)", "Panel H", "Size - D": the letter says which size, these words only whose or that it is one
_SIZE_FILL = {"overall", "outer", "external", "outside", "finished", "nominal", "nom", "max", "maximum", "size", "sizes", "dim", "dims",
              "dimension", "dimensions", "panel", "panels", "module", "element", "piece"}
#: "Unit W", "Total W", "Net W" may be weights: they are sizes only with a unit of length in the header
_SIZE_FILL_WITH_UNIT = {"unit", "total", "net", "clear"}


def _size_letter(raw: str) -> str:
    """"w" for "W (mm)", "Wid. in cm", "Overall W", "Size - W": the one short word of the header that says which size it is."""
    inside = set(_bracket_words(raw))
    if re.search(r"[\u4e00-\u9fff]", raw) or not inside <= _LENGTH_UNIT_WORDS:
        return ""
    words = _header_words(raw)
    fill = _SIZE_FILL | (_SIZE_FILL_WITH_UNIT if inside or _LENGTH_UNIT_WORDS & set(words) else set())
    left = [w for w in words if w not in _LENGTH_UNIT_WORDS and w not in fill]
    return left[0] if len(left) == 1 and (left[0] in _SHORT_DIM_FIELDS or left[0] in ("d", "t")) else ""


@lru_cache(maxsize=8192)
def _field_of(raw: str) -> Optional[Tuple[str, int]]:
    """(field, score) of one header by its own words, or None; whose size or weight it is is not looked at."""
    if not raw or _PLACED_RE.search(raw) or _is_statement(raw):
        return None
    key, low = _norm_header(raw), _plain_header(raw)
    std, score = _synonyms().get(key), 100
    if std in (None, "quantity"):
        counts = _count_header(raw)
        if counts:
            if counts[0] in ("per", "part") or not counts[1]:
                return None             # the pieces of one floor, the glass: never the number of panels by its header alone
            return "quantity", 100 if std else 80
    if not std:
        short = _SHORT_DIM_RE.match(key)
        letter = short.group(1) if short else _size_letter(raw)
        if letter in _SHORT_DIM_FIELDS:
            std, score = _SHORT_DIM_FIELDS[letter], 92
        elif letter:                    # "Overall D (mm)", "Panel T": the one size the other headers leave over
            std, score = THIRD_DIM, 73 if letter == "d" else 71
    if not std:
        signs = _size_signs(raw)
        if len(signs) == 3:
            std, score = "__dims__", 95
        elif signs and "t" not in signs:
            std, score = PAIR_PREFIX + ":".join(_SIGN_FIELD[s] for s in signs), 93
        elif _total_weight_header(raw):
            std, score = "total_weight_kg", 90
    if not std:
        for cand, field, sc in _FUZZY_RULES:
            if cand in key:
                if field == "__dims__" and _VOLUME_HEADER_RE.search(key):
                    continue
                if field in ("length_mm", "width_mm", "height_mm") and _CN_NOT_SIZE_RE.search(key):
                    continue
                if cand == "net" and not _NET_RE.search(low):       # "Cabinet", "Magnet"
                    continue
                if field == "weight_kg" and _OTHER_MEASURE_RE.search(low) and not re.search(r"weight|(?<![a-z])(?:wt|mass)(?![a-z])|重", low):
                    continue
                std, score = field, sc
                break
    if not std:
        found = _cn_field(raw) or _schedule_word_field(raw)
        if not found:
            return None
        std, score = found
    if std in ("weight_kg", "total_weight_kg") and (_FORCE_UNIT_RE.search(str(raw).lower()) or _per_size_weight(raw) or _NOT_A_MASS_RE.search(low)):
        # "Self weight (kN)", "Weight (kg/m2)": a force or a weight per area is not the weight of a piece, a person is asked
        return None
    if std == "height_mm" and _is_cn_thickness(raw):
        std = THICKNESS
    return std, score


def _is_measure(std: str) -> bool:
    return std in _SIZE_FIELDS or std in ("weight_kg", "total_weight_kg") or std.startswith(PAIR_PREFIX)


def _header_field(raw: str, packs: bool = False) -> Optional[Tuple[str, int]]:
    """_field_of, but the size and the weight of the glass, the frame or the crate are not those of the panel: None, and
    the question names the column when the list gives no other. ``packs``: the list counts crates or cartons, so the
    package is the piece."""
    field = _field_of(raw)
    if field and _is_measure(field[0]) and _owner(raw) in (("part",) if packs else ("part", "pack")):
        return None
    return field


# ---- the panel's own sizes have the plainest headers -----------------------------------------------------------------
# "Sill Height (mm)" beside "Size (W x H) mm" made a panel of 1500 x 3900 one of 1500 x 900, "Transom Length (mm)" beside
# Width, Height and Depth pushed the depth out. No list of parts is ever complete (sill, vent, fin, sling, 开启扇, 窗台), so
# it is the other way round: these words say no more than "the size of the panel", and any other one says something else.
_PLAIN_SIZE_WORDS = {
    *_SIZE_SIGN, *_LENGTH_UNIT_WORDS, "widths", "heights", "lengths", "high", "long", "wide", "deep", "thck", "x", "by", "of", "the", "in", "and", "per", "each", "ea", "for",
    "pc", "pcs", "piece", "no", "nos", "size", "sizes", "dim", "dims", "dimension", "dimensions", "measurement", "measurements", "meas", "overall", "outer", "outside",
    "external", "ext", "exterior", "oa", "design", "revised", "rev", "as", "built", "measured", "true", "standard", "std", "average", "avg", "given", "shop", "cargo",
    "finished", "final", "max", "maximum", "total", "actual", "act", "panel", "panels", "pnl", "unit", "units", "element", "member",
    "product", "item", "goods", "system", "fabrication", "fabricated", "production", "manufacturing", "shipping", "transport", "delivery", "approx", "est", "type", "millimetre",
    "millimetres", "millimeter", "millimeters", "centimetre", "centimetres", "centimeter", "centimeters", "metre", "metres", "meter", "meters"}
#: still a size of the panel, only not the exact one: they give way to a plain header, and count when there is no other
_COARSE_SIZE_WORDS = {"module", "nominal", "nom", "floor", "storey", "story", "net", "nett", "clear", "cut", "cutting", "visible", "inner", "inside", "internal"}
#: a part in brackets: "Height (sill)", "Size (vent)"
_PART_OF_PANEL_RE = re.compile(r"(?<![a-z])(?:sill|head|spandrel|vent|vision|transom|mullion|louv(?:re|er)|fin|sunshade|gasket|sealant|silicone|joint|gap|bracket|glass|frame|opening|"
                               r"back\s*pan|shadow\s*box|insulation|stone|tile|sash|window|door|operable|access|sling|cable|hook|stool|rail|tube)s?(?![a-z])")
#: "Glass panel width", "Curtain wall unit height": what kind of panel it is, and no part of it
_KIND_OF_PANEL_RE = re.compile(r"(?<![a-z])(?:glass|glazed|glazing|curtain\s+wall|cw|facade|unitised|unitized|alumini?um|metal|stone|grc|cladding|wall)\s+(?=(?:panel|unit|module|element)s?(?![a-z]))")
_CN_PLAIN_SIZE_RE = re.compile(r"单元体?|板块|加工|制作|设计|实测|理论|标准|构件|组件|幕墙|外形|外廓|外包|外框|外观|整体|成品|实际|最大|总|尺寸|规格|型号|大小|长度|宽度|高度|厚度|深度|进深|折边|单位|毫米|厘米|公分|英寸|英尺|"
                               r"[长宽高厚深板的乘米每件块樘与和及或公称标名义分格模数净下料内层]")
_CN_COARSE_SIZE_RE = re.compile(r"分格|模数|公称|标称|名义|净|下料|内|层")


@lru_cache(maxsize=4096)
def _size_words(raw: str) -> int:
    """2 when the header says no more than which size of the panel it is ("Overall Width (mm)", 板块高度), 1 when it is a
    coarse or a smaller size of it ("Module width", "Clear height", 分格尺寸), 0 when one word of it is not known here or
    names a part ("Sill Height", "Spandrel Size", 开启扇尺寸, "Height above ground")."""
    low = _INCLUDES_RE.sub(" ", _plain_header(raw)).replace("ç", "c")
    low = _KIND_OF_PANEL_RE.sub(" ", re.sub(r"(?<![a-z])o\s*/\s*a(?![a-z])", "oa", low))
    outside = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", low)
    words = {w for w in _WORD_SPLIT.split(outside) if w and not re.fullmatch(r"\d+|[lwhdtb]\d|[lwhdtb](?:x(?:[lwhdtb]|th|thk|thick)){1,2}", w)}
    rest = "".join(re.findall(r"[\u4e00-\u9fff]", outside))
    if words - _PLAIN_SIZE_WORDS - _COARSE_SIZE_WORDS or _CN_PLAIN_SIZE_RE.sub("", rest) or _PART_OF_PANEL_RE.search(low):
        return 0
    return 1 if words & _COARSE_SIZE_WORDS or _LESS_RE.search(low) or _CN_COARSE_SIZE_RE.search(rest) else 2


def _own_sizes_first(found: Dict[str, List[Tuple[int, str]]]) -> Dict[str, List[Tuple[int, str]]]:
    """Without the size columns that are not the panel's own. Where the plain headers give two sizes or more, a header with
    another word in it neither replaces one of them nor fills the third: that one is asked for. A coarse size ("Module
    width") fills a gap, as before. Where no two plain ones stand - all headers say "Cladding ..." - all are looked at."""
    sizes = [std for std in found if std in _SIZE_FIELDS or std.startswith(PAIR_PREFIX)]

    def covers(std: str) -> set:
        if std.startswith(PAIR_PREFIX):
            return set(std[len(PAIR_PREFIX):].split(":"))
        return {"__dims__": {"width_mm", "height_mm", THIRD_DIM}, THICKNESS: {THIRD_DIM}, BREADTH: {"width_mm"}}.get(std, {std})

    plain = {std: covers(std) for std in sizes if any(_size_words(raw) == 2 for _order, raw in found[std])}
    given = set().union(*plain.values())
    out = dict(found)
    for std in sizes:
        beside = set().union(*(fields for other, fields in plain.items() if other != std))
        kept = [(order, raw) for order, raw in found[std] if _size_words(raw) == 2 or (
            len(given) < 2 if _size_words(raw) == 0 else std in plain or not (covers(std) <= beside or len(given) >= 3))]
        out[std] = kept
        if not kept:
            del out[std]
    return out


# ---- the column with the marks ----------------------------------------------------------------------------------------
# "Panel Type", "Item No.", "Tag", "Assembly Mark", 板块类型, 玻璃编号: 68 of 125 headers that people use were not known, and a
# list in which every figure was found was refused. No list of names is complete, so the words only say how likely a column
# is; its cells decide (short texts, another one in most rows), and the reading says which column was taken.
_KIND_OF_MARK = {"mark", "marks", "marking", "markings", "mk", "mks"}
_KIND_OF_ID = {"tag", "tags", "ref", "refs", "reference", "id", "ids", "identification", "code", "codes", "no", "nos", "nr", "number", "num", "name"}
_KIND_OF_TYPE = {"type", "types", "typ", "model"}
_THE_PANEL = {"panel", "panels", "unit", "units", "module", "modules", "element", "elements", "facade", "cw", "curtain", "wall", "unitised", "unitized"}
_OTHER_GOODS = {"assembly", "component", "part", "piece", "member", "item", "product", "material", "cladding", "window", "door", "louvre", "louver", "stone", "grc", "sku",
                "article"}
_LAST_RESORT = {"glass", "glazing", "drawing", "dwg", "position", "pos", "crate", "case", "box", "package", "pkg", "stillage", "rack", "bundle", "pallet"}
_CN_MARK_LIKE_RE = re.compile(r"编号|号$|标识|标记|型号?$|类型|种类|^(?:板块|单元板?块?|构件|组件)$")
_CN_NO_MARK_RE = re.compile(r"项目|工程|合同|招标|投标|订单|批|楼|层|区|轴|车|厂家|供应商|文件|编制|序|行号|日期|电话|柜号")


@lru_cache(maxsize=4096)
def _mark_header(raw: str) -> int:
    """How surely the header stands over the marks of the pieces: 6 "Panel Mark", 5 "Marks", "Unit ID", 4 "Panel Type", 3 "Tag", 2
    "Item No.", "Assembly", 1 "Glass Ref", "Drawing No.", "Crate No." (when nothing else names the pieces), 0 for any other."""
    if not raw or _PLACED_RE.search(raw) or _is_statement(raw):
        return 0
    counts, low = _count_header(raw), unicodedata.normalize("NFKD", _plain_header(raw)).encode("ascii", "ignore").decode()
    if counts and counts[1] or (_field_of(raw) or ("id",))[0] not in ("id", "name", "part_no", "category", "spec"):
        return 0
    cn = "".join(re.findall(r"[\u4e00-\u9fff]", re.sub(r"\([^)]*\)", "", _plain_header(raw))))
    if cn:
        if _CN_NO_MARK_RE.search(cn) or not _CN_MARK_LIKE_RE.search(cn):
            return 0
        return 1 if re.search(r"玻璃|图|材料|箱|架|包", cn) else 5 if re.search(r"(?:板块?|单元|构件|组件).*(?:编号|号|标)", cn) else 4 if re.search(r"板块?|单元|构件|组件", cn) else 3
    words = [w for w in _WORD_SPLIT.split(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", low)) if w and w not in ("of", "the", "s", "n", "new")]
    said = set(words)
    if not said or said - _KIND_OF_MARK - _KIND_OF_ID - _KIND_OF_TYPE - _THE_PANEL - _OTHER_GOODS - _LAST_RESORT or said <= {"no", "nos", "nr", "number", "num", "wall"}:
        return 0
    if said & _LAST_RESORT:
        return 1
    if said & _KIND_OF_MARK:
        return 6 if said & _THE_PANEL else 5
    if said & _THE_PANEL:
        return 5 if said & _KIND_OF_ID else 4 if said & _KIND_OF_TYPE else 3
    return 2 if said & (_OTHER_GOODS | _KIND_OF_TYPE) else 3


def _rank(std: str, raw: str) -> Tuple[int, ...]:
    """What goes before the score when two headers give the same field."""
    if std == "id":
        return (0 if _norm_header(raw) in _SERIAL_KEYS else 2 if _mark_header(raw) in (5, 6) and re.search(r"(?<![a-z])(?:marks?|mk)(?![a-z])|编号|板号", _plain_header(raw)) else 1,)
    if std == "quantity":
        return (_COUNT_RANK[(_count_header(raw) or ("plain", True))[0]],)
    if std in ("weight_kg", "total_weight_kg"):
        return _weight_kind(raw), 1 if _weight_says(raw) == "one" else 0
    if std in _SIZE_FIELDS or std.startswith(PAIR_PREFIX):
        return ((1 if _owner(raw) == "own" else 0) if _size_words(raw) == 2 else _size_words(raw) - 2,)
    return (0,)


def _counts_packs(headers: Sequence[Any]) -> bool:
    """The rows of the list are crates or cartons: "Qty (ctns)", 箱数, "No. of crates" and no column that counts panels.
    "Qty/crate | No. of crates" counts panels: so many in each crate."""
    kinds = {found[0] for found in (_count_header(str(h or "").strip()) for h in headers) if found and found[1]}
    return "pack" in kinds and not kinds - {"pack", "part", "per"} and not any(_per_pack(str(h or "").strip()) for h in headers)


def _per_pack(raw: str) -> bool:
    """"Qty/crate", "Panels per stillage", 每箱块数: the pieces in one package."""
    kind = _count_header(raw)
    return bool(kind and kind[0] == "per" and (_PACK_RE.search(_plain_header(raw)) or re.search(r"每[箱架托包]", raw)))


def _lists_packages(headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> bool:
    """The only sizes of the list are those of a carton, crate or pallet ("外箱尺寸", "Carton size (cm)") and nothing in it
    speaks of a panel: the package is the piece. In a panel list the size of the crate is no size of the panel."""
    sizes = [h for h in headers if (_field_of(h) or ("",))[0] in _SIZE_FIELDS or (_field_of(h) or ("",))[0].startswith(PAIR_PREFIX)]
    return bool(sizes) and all(_owner(h) == "pack" for h in sizes) and not _speaks_of_panels(headers, rows)


def _speaks_of_panels(headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> bool:
    return any(_PANEL_NAME_RE.search(h) for h in headers) or any(
        isinstance(v, str) and len(v) <= _LONG_TEXT and _PANEL_NAME_RE.search(v) for r in rows if r for v in r.values())


def _candidates(headers: Sequence[Any], packs: Optional[bool] = None) -> Dict[str, List[Tuple[int, str]]]:
    """field -> [(position, header)] of every column that may give it, the best one first."""
    packs = _counts_packs(headers) if packs is None else packs
    found: Dict[str, List[Tuple[Tuple[Any, ...], int, str]]] = {}
    for order, h in enumerate(headers):
        raw = str(h or "").strip()
        field = _header_field(raw, packs)
        if field:
            found.setdefault(field[0], []).append(((*_rank(field[0], raw), field[1], -order), order, raw))
    return _own_sizes_first({std: [(order, raw) for _key, order, raw in sorted(items, reverse=True)] for std, items in found.items()})


def _place_thickness(best: Dict[str, Tuple[int, str]], covered: set) -> None:
    """厚 is the height of a lying panel when 高 is not there (长, 宽, 厚). With 宽, 高, 厚 and no 长 - how a panel is
    written in a Chinese factory list - 高 is the long side: it becomes the length and 厚 the height, and the reading
    says so (height_used_as_length). Beside a pair (宽x高) it is the size the pair leaves over. With 长, 宽 and 高 all
    there, 厚 is not read."""
    thickness = best.pop(THICKNESS, None)
    if not thickness:
        return
    left = [k for k in ("length_mm", "width_mm", "height_mm") if k not in best and k not in covered]
    if not covered and "height_mm" in best and "width_mm" in best and "length_mm" not in best:
        best["length_mm"], best["height_mm"] = best["height_mm"], thickness
    elif "height_mm" in left:
        best["height_mm"] = thickness
    elif len(left) == 1:
        best[left[0]] = thickness


def _assemble(best: Dict[str, Tuple[int, str]]) -> Dict[str, str]:
    """header -> field, from the one column chosen for each field: here the columns that only fill a gap find their place."""
    best = dict(best)
    covered = {k for std in best if std.startswith(PAIR_PREFIX) for k in std[len(PAIR_PREFIX):].split(":")}
    breadth = best.pop(BREADTH, None)
    if breadth and "width_mm" not in best and "width_mm" not in covered and {"height_mm", "length_mm", THIRD_DIM, THICKNESS} & set(best):
        best["width_mm"] = breadth
    if "__dims__" in best:
        best.pop(THICKNESS, None)
    _place_thickness(best, covered)
    third = best.pop(THIRD_DIM, None)
    if third and "__dims__" not in best:
        # a depth / thickness column is the one dimension the other headers leave over, and nothing else
        left = [k for k in ("length_mm", "width_mm", "height_mm") if k not in best and k not in covered]
        if len(left) == 1:
            best[left[0]] = third
    return {raw: std for std, (_order, raw) in sorted(best.items(), key=lambda kv: kv[1][0])}


def _height_used_as_length(colmap: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """(the 高 column read as length, the 厚 column) when _place_thickness swapped them."""
    raw = {std: h for h, std in colmap.items()}
    length, height = raw.get("length_mm", ""), raw.get("height_mm", "")
    if _is_cn_thickness(height) and "高" in str(length) and "长" not in str(length):
        return length, height
    return None


def build_column_map(headers: Sequence[Any]) -> Dict[str, str]:
    """原表头 → 标准字段，只看表头：同名字段先看它量的是什么（_rank），再看分数，平手时取靠前的表头。
    rows_to_ir 还会看格子里的数（_settle_columns）：两列都像件数、都像重量时，表头说不清的由数字来定，或者问人。"""
    return _assemble({std: items[0] for std, items in _candidates(headers).items()})


_CELL_UNIT = r"(?:mm|cm|m|inches|inch|in|ft|毫米|厘米|米|英寸|英尺|[\"″”]|['′])"
_CELL_UNIT_RE = re.compile(r"\d\s*(" + _CELL_UNIT[3:-1] + r")", re.I)
#: numbers joined by x, ×, * (or /): how many there are decides what they are, "100x50x20x2.5" is no size of a piece
_SIZE_CHAIN_RE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?:\s*" + _CELL_UNIT + r"?\s*([x×*✕/])\s*\d+(?:\.\d+)?)+", re.I)
_UNIT_TO_MM = {
    "mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0,
    "in": 25.4, "inch": 25.4, "inches": 25.4, "英寸": 25.4, '"': 25.4, "″": 25.4, "”": 25.4,
    "ft": 304.8, "英尺": 304.8, "'": 304.8, "′": 304.8,
}


def _cells_length_scale(values: Sequence[Any]) -> Optional[float]:
    """单元格自己写了单位（48" / 120cm）且全列一致时，返回乘到 mm 的系数；否则 None。"""
    found = set()
    for v in values:
        m = _CELL_UNIT_RE.search(str(v)[:_LONG_TEXT]) if v is not None else None
        if m:
            found.add(_UNIT_TO_MM[m.group(1).lower()])
    return found.pop() if len(found) == 1 else None


def _parse_dim_triple(v: Any) -> Optional[Tuple[float, float, float]]:
    """从「1200 x 400 x 300」这类合并尺寸单元格里取出三个数；四个数连乘的（型材截面）不是尺寸。"""
    if v is None or isinstance(v, (int, float)) or len(str(v)) > _LONG_TEXT:
        return None
    for m in _SIZE_CHAIN_RE.finditer(_cell_string(str(v))):
        numbers = re.findall(r"\d+(?:\.\d+)?", m.group(0))
        if len(numbers) == 3:
            return float(numbers[0]), float(numbers[1]), float(numbers[2])
    return None


def _to_float(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    s = re.sub(r"[^\d.\-eE]", "", s)
    if not s or s in ("-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# A weight or size cell is one number and, when the person wrote it, the unit: "0.45 t", "0,45 t", "4.2 m", "400 lb".
# _to_float dropped every letter, so 0.45 t was read as 0.45 kg and "35 kg/m2" as 352 kg. Here the unit in the cell
# decides, a unit that is not one of these goes to a person, and so does a cell that is not one number ("450-460").
_CELL_KG = {"kg": 1.0, "kgs": 1.0, "kilo": 1.0, "kilos": 1.0, "kilogram": 1.0, "kilograms": 1.0, "公斤": 1.0, "千克": 1.0,
            "t": 1000.0, "ton": 1000.0, "tons": 1000.0, "tonne": 1000.0, "tonnes": 1000.0, "mt": 1000.0, "吨": 1000.0, "公吨": 1000.0,
            "lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237, "磅": 0.45359237,
            "g": 0.001, "gram": 0.001, "grams": 0.001, "克": 0.001}
_CELL_MM = {"mm": 1.0, "millimetre": 1.0, "millimetres": 1.0, "millimeter": 1.0, "millimeters": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "公分": 10.0,
            "centimetre": 10.0, "centimetres": 10.0, "centimeter": 10.0, "centimeters": 10.0,
            "m": 1000.0, "metre": 1000.0, "metres": 1000.0, "meter": 1000.0, "meters": 1000.0, "米": 1000.0,
            "in": 25.4, "inch": 25.4, "inches": 25.4, "英寸": 25.4, '"': 25.4, "ft": 304.8, "feet": 304.8, "foot": 304.8, "英尺": 304.8, "'": 304.8}
_NUMBER_CELL_RE = re.compile(
    r"([+-]?(?:[1-9]\d{0,2}(?:[, ]\d{3})+(?!\d)(?:\.\d+)?|[1-9]\d{0,2}(?:\.\d{3})+,\d+|\d+(?:[.,]\d+)?|\.\d+)(?:e[+-]?\d+)?)(.*)", re.S)
_PER_PIECE_TAIL_RE = re.compile(r"\s*(?:/|per\b|each\b|ea\b|每)\s*(?:pcs?|pieces?|ea|each|panels?|units?|nos?|件|块|樘|个)?\.?$")
_NOTHING_WRITTEN = {"", "-", "--", "—", "–", "/", "."}


class _DecimalComma(str):
    """A cell of a list in which a comma is the decimal sign: "3,875" is 3.875 there and "1.500" is 1,500. Shown as it is
    written."""


def _cell_string(v: Any) -> str:
    """Full-width digits and brackets to ASCII, quote marks for inch and foot kept as such, lower case."""
    text = str(v).replace("″", '"').replace("”", '"').replace("“", '"').replace("′", "'").replace("’", "'")
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()
    if isinstance(v, _DecimalComma):
        text = re.sub(r"(?<=\d)\.(?=\d{3}(?!\d))", "", text)                    # 1.234,5 and 1.500
        text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    return text


def _bare_unit(v: Any) -> str:
    """"(mm)", "[磅]", "kg." -> the unit alone."""
    return _cell_string(v).strip("()[]【】. ")


def _number_text(text: str) -> float:
    if re.search(r"\.\d{3},\d", text):                                  # 1.234,5
        text = text.replace(".", "").replace(",", ".")
    elif re.search(r"[1-9]\d{0,2}(?:[, ]\d{3})+(?:\.|e|$)", text):       # 1,234.5 / 1 500
        text = re.sub(r"[, ]", "", text)
    return float(text.replace(",", "."))                                  # 0,45


def _measure(v: Any, units: Dict[str, float]) -> Tuple[str, float, Optional[float]]:
    """One weight or size cell -> (state, number, factor of the unit written in the cell or None).

    missing      nothing written
    ok           one number; the factor is None when the cell names no unit (the column's unit then counts)
    unit         one number with a unit that is not a weight / length of a piece ("35 kg/m2", "4.4 kN")
    unreadable   something else ("TBC", "450-460", "approx 450")"""
    if v is None:
        return "missing", 0.0, None
    if isinstance(v, bool):
        return "unreadable", 0.0, None
    if isinstance(v, (int, float)):
        return ("ok", float(v), None) if math.isfinite(float(v)) else ("unreadable", 0.0, None)
    if len(str(v)) > _LONG_TEXT:
        return "unreadable", 0.0, None
    text = _cell_string(v)
    if text in _NOTHING_WRITTEN:
        return "missing", 0.0, None
    m = _NUMBER_CELL_RE.fullmatch(text)
    if not m or re.match(r"[\d.,]*\d", m.group(2)):
        return "unreadable", 0.0, None
    number, rest = _number_text(m.group(1)), m.group(2).strip()
    unit = rest.rstrip(". ")
    if not unit:
        return "ok", number, None
    if unit not in units:
        unit = _PER_PIECE_TAIL_RE.sub("", unit).rstrip(". ")
    if unit in units:
        return "ok", number, units[unit]
    return ("unit" if re.match(r"[a-z\u4e00-\u9fff\"']", rest) else "unreadable"), number, None


def _half_step(v: Any) -> float:
    """Half a unit of the last decimal written in a cell: 308.3 -> 0.05, 3700 -> 0.5. What rounding can explain."""
    if isinstance(v, (int, float)):
        text = repr(int(v)) if float(v).is_integer() else repr(float(v))
    else:
        m = _NUMBER_CELL_RE.match(_cell_string(v))
        text = m.group(1) if m else ""
        if re.search(r"[1-9]\d{0,2}(?:[, ]\d{3})+(?:\.|e|$)", text):
            text = re.sub(r"[, ]", "", text)
        text = text.replace(",", ".")
    digits, _e, power = text.partition("e")
    decimals = len(digits.partition(".")[2]) - (int(power) if re.fullmatch(r"[+-]?\d+", power) else 0)
    return 0.5 * 10.0 ** -max(0, decimals) if digits else 0.0


def _cell_sizes(v: Any, n: int) -> Optional[Tuple[Tuple[float, ...], Optional[Tuple[float, ...]]]]:
    """"4.2 m x 1.5 m x 250 mm" / "1,500 x 3,900 mm" -> the n numbers and the factor of each unit, None when the cell
    names no unit. A unit written once, at the end, counts for all. None: not n sizes, or a unit on some of them only."""
    if v is None or isinstance(v, (int, float)):
        return None
    parts = re.split(r"\s*[x×*✕]\s*" if n == 2 else r"\s*[x×*✕/]\s*", _cell_string(str(v)))
    if len(parts) != n:
        return None
    if isinstance(v, _DecimalComma):
        parts = [_DecimalComma(p) for p in parts]
    read = [_measure(part, _CELL_MM) for part in parts]
    if any(state != "ok" or number <= 0 for state, number, _f in read):
        return None
    factors = [f for _s, _n, f in read]
    if all(f is None for f in factors) and any(re.search(r"\d,\d{1,2}(?!\d)", _cell_string(part)) for part in parts):
        return None         # "1,5 x 3": a decimal comma or a separator, not decided here
    if all(f is None for f in factors):
        return tuple(x[1] for x in read), None
    if all(f is None for f in factors[:-1]):
        factors = [factors[-1]] * n
    if any(f is None for f in factors):
        return None
    return tuple(x[1] for x in read), tuple(float(f) for f in factors if f is not None)


#: 一个件数，可带尾随单位词："8" / "8件" / "10 pcs" / "3 EA" / "1,200"。逗号只认千分位；
#: "1,5"、"10/12"、"2-3"、"约5" 这类读不出唯一件数的写法一律不匹配。
#: 单位词只认表示「一件」的这些：原先任何 12 个字母以内的词都放行，"2 pairs" 读成 2 件（实为 4 块板），
#: "3 crates"、"6托"、"2箱" 读成 3 / 6 / 2 件——几箱、几托里有几块板，表上没写，得问人。
_ONE_PIECE_WORDS = (r"pcs?|pces?|pieces?|nos?|nr|ea|each|units?|panels?|pnls?|sets?|modules?|elements?|members?|items?|off|qty|"
                    r"件|块|片|樘|套|个|张|只|支|根|条|扇|榀|枚|面|台|块板")
_QTY_TEXT = re.compile(
    r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:e\+?\d+)?)\s*(?:(?:" + _ONE_PIECE_WORDS + r")(?:\(e?s\))?)?\s*\.?", re.I
)
#: the same with a word for a crate or carton, when the header says that crates or cartons are what is counted
_QTY_PACK_TEXT = re.compile(r"(\d+)\s*(?:crates?|cartons?|ctns?|cases?|boxes|box|packages?|pkgs?|pallets?|plts?|bundles?|箱|托|包|捆|架)\s*\.?", re.I)


def _quantity_cell(v: Any, packs: bool = False) -> Tuple[str, int]:
    """数量格 → (状态, 件数)。只有 ok / missing 的件数可用。packs：表头数的就是箱（“箱数”“Qty (ctns)”），“3箱”即 3。

    missing  没写 → 1 件，但只有整张表没有数量列时才算数（逐箱列行的装箱单）；有数量列而这一格空着，rows_to_ir 记为问题，不出方案
    ok       正整数
    zero     明写 0：这一行本次不发，调用方跳过并计数——照字面读，不是猜
    invalid  负数 / 小数 / 非数值 / 布尔 / NaN / inf / 不是“件”的单位（2 pairs、3箱）：没有哪种读法是表上写的意思，不猜

    此前走 _to_float + max(1, int(x or 1))：2.7 装成 2 件，"abc" 装成 1 件，"3 EA" 因为
    正则留下了字母 E 解析失败也装成 1 件，-3 的行整行消失，NaN / inf 直接抛异常。
    """
    if v is None:
        return "missing", 1
    if isinstance(v, bool):
        return "invalid", 0
    if isinstance(v, (int, float)):
        number = float(v)
    else:
        s = unicodedata.normalize("NFKC", str(v)).strip().strip("　")
        if not s:
            return "missing", 1
        if len(s) > _LONG_TEXT:
            return "invalid", 0
        if isinstance(v, _DecimalComma):
            s = re.sub(r"(?<=\d),(?=\d)", ".", s)          # "4,000" beside decimal commas is 4 and not 4,000
        m = _QTY_TEXT.fullmatch(s) or (_QTY_PACK_TEXT.fullmatch(s) if packs else None)
        if not m:
            return "invalid", 0
        number = float(m.group(1).replace(",", ""))
    if not math.isfinite(number):
        return "invalid", 0
    if number == 0:
        return "zero", 0
    if number < 0 or number != int(number):
        return "invalid", 0
    return "ok", int(number)


# ---- the unit that a header names ------------------------------------------------------------------------------------
# On whole words of the header as it is written. The spaces were taken out first, so "Unit Wt lbs" was "unitwtlbs", no
# unit was found, 992 lb were read as 992 kg and the reading said that the column names no unit.
_LB = 0.45359237
_WEIGHT_UNIT_TOKENS: Tuple[Tuple[str, float], ...] = (
    (r"(?<![a-z0-9])(?:us|short)\s*tons?", 907.18474), (r"(?<![a-z0-9])(?:long|uk|imperial)\s*tons?", 1016.0469088),
    (r"(?<![a-z0-9])(?:lbs?|pounds?)", _LB), (r"(?<![a-z0-9])(?:tonnes?|tons?|mts?)|(?<![a-z0-9.])t", 1000.0))
_LENGTH_UNIT_TOKEN_RE = re.compile(r"(?<![a-z0-9.])(millimet(?:er|re)s?|centimet(?:er|re)s?|met(?:er|re)s?|m|inch(?:es)?|in|feet|foot|ft)(?![a-z0-9²³])"
                                   r"|(英寸|英尺|公尺|米)|(\")|((?:^|(?<=[\s(\[a-z]))'(?=$|[)\]\s]))")
_LENGTH_UNIT_MM = {"mi": 1.0, "ce": 10.0, "me": 1000.0, "m": 1000.0, "in": 25.4, "fe": 304.8, "fo": 304.8, "ft": 304.8,
                   "英寸": 25.4, "英尺": 304.8, "公尺": 1000.0, "米": 1000.0, '"': 25.4, "'": 304.8}


def _header_weight_unit(header: Any) -> Optional[float]:
    """kg per unit of the weight unit the header itself names, else None: "Unit Wt lbs", "Weight (lb/pc)", "重量t"."""
    s = _plain_header(header)
    joined = s.replace(" ", "")
    if "kg" in joined or re.search(r"公斤|千克|(?<![a-z])kilo", s):
        return 1.0
    if "吨" in s:
        return 1000.0
    if "磅" in s:
        return _LB
    if "斤" in s:
        return 0.5
    for token, factor in _WEIGHT_UNIT_TOKENS:
        if re.search(rf"(?:{token})(?![a-z0-9])", s):
            return factor
    if "克" in s or re.search(r"[(\[_/]\s*g(?:rams?)?\s*(?:$|[)\]/])|\sg(?:rams?)?$", s):
        return 0.001
    return None


def _header_length_unit(header: Any) -> Optional[float]:
    """mm per unit of the length unit the header itself names, else None: "Width inches", "Height in mm", "宽(厘米)"."""
    s = _plain_header(header)
    joined = s.replace(" ", "")
    if "mm" in joined or re.search(r"毫米|公厘", s):
        return 1.0
    if "cm" in joined or re.search(r"厘米|公分", s):
        return 10.0
    found = [next(g for g in m.groups() if g) for m in _LENGTH_UNIT_TOKEN_RE.finditer(s)]
    if len(found) > 1:
        found = [word for word in found if word != "in"] or found           # "Height in feet": a preposition
    if not found:
        return None
    word = found[-1]
    return _LENGTH_UNIT_MM.get(word) or _LENGTH_UNIT_MM.get(word[:2])


def _header_has_length_unit(header: str) -> bool:
    """表头是否明写了长度单位。明写的听表头的，没写才看单元格和量级。"""
    return _header_length_unit(header) is not None


def _infer_length_scale(header: str, values: List[Optional[float]]) -> float:
    """返回乘到 mm 的系数。"""
    named = _header_length_unit(header)
    if named is not None:
        return named
    # 启发式：中位值 < 30 → 可能是 m；< 300 且字段叫 length → cm 少见，按 mm
    nums = [x for x in values if x is not None and x > 0]
    if not nums:
        return 1.0
    nums_sorted = sorted(nums)
    mid = nums_sorted[len(nums_sorted) // 2]
    if mid <= 25:
        return 1000.0  # meters
    if mid <= 300 and "m" in _norm_header(header):
        return 1000.0
    return 1.0


def _infer_weight_scale(header: str, values: List[Optional[float]]) -> float:
    """返回乘到 kg 的系数：表头写了单位听表头的（吨当公斤是 1000 倍的错，磅当公斤是 2.2 倍的错），没写才看量级。"""
    named = _header_weight_unit(header)
    if named is not None:
        return named
    nums = [x for x in values if x is not None and x > 0]
    if nums:
        mid = sorted(nums)[len(nums) // 2]
        if mid > 50000:
            return 0.001
    return 1.0


def _header_has_weight_unit(header: str) -> bool:
    """Whether the header itself names the unit of the weight ("kg", "(t)", "吨", "lbs")."""
    return _header_weight_unit(header) is not None


def normalize_category(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return "generic"
    key = s.lower()
    if key in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[key]
    if s in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[s]
    for k, v in CATEGORY_ALIASES.items():
        if k in s or k in key:
            return v
    return s  # keep free text; caller may still use as-is


# 最近一次 rows_to_ir 清洗统计（parse_table_* 读取，避免改动返回类型）
_LAST_CLEAN_STATS: Dict[str, Any] = {}

# How the last table was read: which sheet row held the header, which columns were read as what and in which unit,
# which were not read, which rows were skipped as totals, and the sheet row of every kept row (so a question to a
# person can name the row). parse_table_* put it under "reading"; the materials themselves are unchanged.
_LAST_READING: Dict[str, Any] = {}

# "TOTAL", "Sub-total L5", "Grand Total", "Total weight": a sum row, not cargo. Checked in the name and the mark
# column. It must be followed by nothing, punctuation or a word that says what is summed: "Total station" is cargo.
# A dash counts only with a space after it ("TOTAL - L9"): "Total-glass panel" and the mark "TOTAL-01" are cargo.
# And a row that gives a size is cargo whatever its label says (see rows_to_ir): a sum row has no size.
_SUMMARY_LABEL_RE = re.compile(
    r"^(?:grand\s*|sub[\s\-]*|s\s*/\s*)?totals?(?:\s*$|\s*[:：(=]|\s*[\-–](?:\s|$)|\s+\d|\s+(?:for|of|on|this|page|sheet|level|lvl|floor|block|"
    r"elevation|zone|l\d+|weight|wt|mass|qty|quantity|kg|t|pcs|pieces|nos?|number|panels?|units?|modules|items|area|amount|gross|nett?|delivery|carried|brought|[cb]\s*/\s*f)\b)",
    re.I,
)
#: the same in other words, as the whole label: "Carried forward", "Total / 合计", "合计 Total", "Overall"
_OTHER_SUM_RE = re.compile(r"(?:total\s+)?(?:carried|brought)\s+(?:forward|to\s+[\w ]{1,30})|[cb]\s*/\s*f|overall(?:\s+total)?|ttl|sum(?:\s+total)?|summary|totals?\s*[/|]?\s*(?:合计|总计|小计|共计)|"
                           r"(?:合计|总计|小计|共计)\s*[/|]?\s*(?:grand\s*|sub[\s\-]*)?totals?", re.I)


def _label_text(v: Any) -> str:
    """A label as it is compared: 合  计 -> 合计, "T O T A L" -> "TOTAL", full-width signs in ASCII."""
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(v)[:_LONG_TEXT])).strip()
    text = re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", text)
    return text.replace(" ", "") if re.fullmatch(r"(?:[A-Za-z] ){2,}[A-Za-z]\s*:?", text) else text


def last_clean_stats() -> Dict[str, Any]:
    """返回最近一次 rows_to_ir 的清洗计数。"""
    return dict(_LAST_CLEAN_STATS)


def last_reading() -> Dict[str, Any]:
    """How the last rows_to_ir / load_* call read its table (see _LAST_READING)."""
    return json.loads(json.dumps(_LAST_READING, default=str))


def _is_summary_label(v: Any) -> bool:
    return v is not None and not isinstance(v, (int, float)) and bool(_SUMMARY_LABEL_RE.match(_label_text(v)) or _OTHER_SUM_RE.fullmatch(_label_text(v).strip(" :.")))


# ---------------------------------------------------------------------------------------------------------
# what a person is told about the list: rows not used, assumptions, problems

#: field of a problem -> the word a person knows
_FIELD_WORDS = {"mark": ("panel mark", "板块编号"), "quantity": ("quantity", "数量"), "weight": ("weight", "重量"), "size": ("size", "尺寸"),
                "length_mm": ("length", "长"), "width_mm": ("width", "宽"), "height_mm": ("height", "高")}
_SIZE_KEYS = ("length_mm", "width_mm", "height_mm")
#: more rows than this with the same problem are written as one entry that names all the rows
_SAME_PROBLEM_ROWS = 3
#: a panel (thin next to its face) outside this mass per face area is a wrong unit or a typing error, kg/m2
PANEL_KG_PER_M2 = (3.0, 1000.0)
#: anything else, by volume: below a loose empty carton, above solid steel, kg/m3
PIECE_KG_PER_M3 = (5.0, 9000.0)
MIN_LENGTH_MM, MIN_FACE_MM, MAX_SIZE_MM = 50.0, 20.0, 30000.0


def _cell_words(v: Any, limit: int = 60) -> str:
    from packing_assistant.tools.pack_ship_solve import cell_text

    return cell_text(v, limit)


def _plain(number: float) -> str:
    return f"{number:,.3f}".rstrip("0").rstrip(".")


def _row_list(numbers: Iterable[Any], limit: int = 12) -> str:
    """[2, 3, 4, 8] -> "2 to 4, 8"."""
    spans: List[List[int]] = []
    for n in sorted({int(x) for x in numbers if x}):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    words = [str(a) if a == b else f"{a} to {b}" if b > a + 1 else f"{a}, {b}" for a, b in spans]
    return ", ".join(words[:limit]) + (f" and {len(words) - limit} more" if len(words) > limit else "")


def _rows_text(numbers: Sequence[Any]) -> Tuple[str, str]:
    named = [n for n in numbers if n]
    if not named:
        return f"{len(numbers)} row{'s' if len(numbers) != 1 else ''}", f"{len(numbers)} 行"
    text = _row_list(named)
    return f"row{'s' if len(set(named)) > 1 else ''} {text}", f"第 {text.replace(' to ', '-').replace(', ', '、').replace(' and ', '、另有 ').replace(' more', ' 处')} 行"


def _grouped(problems: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The problems as a person reads them: the same mistake in many rows (a weight column in tonnes) is one entry
    with every row in "rows", not fifty sentences. Up to three rows are written one by one."""
    groups: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for n, item in enumerate(problems):
        key = (item["code"], item["field"]) if item["row"] else ("single", n)
        groups.setdefault(key, []).append(item)
    out: List[Dict[str, Any]] = []
    for items in groups.values():
        if len(items) <= _SAME_PROBLEM_ROWS:
            out += [{**item, "rows": item.get("rows") or ([item["row"]] if item["row"] else [])} for item in items]
            continue
        numbers = [item["row"] for item in items]
        en, zh = _rows_text(numbers)
        first = items[0]
        out.append({**first, "rows": numbers, "text": f"{len(items)} rows have the same problem ({en}). The first one: {first['text']}",
                    "text_zh": f"{len(items)} 行有同样的问题（{zh}）。第一处：{first['text_zh']}"})
    return sorted(out, key=lambda item: item["row"] or 0)


def _label(row_no: Optional[int], mark: str) -> Tuple[str, str]:
    """"Row 5 (P04)" / "第 5 行（P04）"; without a row number the mark alone."""
    ident = _cell_words(mark) if mark else ""
    if row_no:
        return f"Row {row_no}" + (f" ({ident})" if ident else ""), f"第 {row_no} 行" + (f"（{ident}）" if ident else "")
    return (f"Row {ident}", f"{ident} 这一行") if ident else ("A row", "有一行")


def _mark_shape(text: Any) -> str:
    return re.sub(r"\d+", "9", re.sub(r"[^\W\d_]+", "A", re.sub(r"\s+", " ", str(text or "")).strip()))


# "Level 5", "L5", "Zone B", "5F", "5层", "东立面": a heading between the rows, when nothing else is in its row
_HEADING_RE = re.compile(r"^(?:l|lvl|level|floor|flr|zone|block|blk|tower|elevation|grid|bay|stage|phase|area|section|part|batch|shipment|"
                         r"delivery|lot|east|west|north|south)\b[\s\-.:#]*[a-z0-9]{0,5}(?:\s+(?:elevation|side|tower|level|floor))?$|^l?\d{1,3}\s*/?\s*f$|"
                         r"^l\d{1,3}$|^第?[\d一二三四五六七八九十]+\s*(?:层|楼|区|批|段)$|^[东南西北]+(?:立面|侧|区|面)$", re.I)
_NOTE_RE = re.compile(r"^(?:prepared|checked|approved|reviewed|verified|issued|signed|signature|notes?|remarks?|date|rev(?:ision)?|legend|"
                      r"end of (?:list|table|schedule)|page)\b|^(?:编制|制表|审核|审批|批准|复核|校对|日期|签字|签名|备注|说明|注)", re.I)
_CN_SUMMARY_RE = re.compile(r"^(?:本页|本层|本批|本区|本车|全部|总)?(?:合计|小计|总计|汇总|累计|共计)(?:数量|件数|块数|重量|面积)?\s*(?:$|[:：(（\d])|^\S{1,8}\s*(?:小计|合计)$|"
                            r"^(?:总数量?|总件数|总块数|总重量?|总和|小结)\s*[:：]?$|^共\s*\d+\s*[件块片樘套张]$")


def _reads_as_total(text: Any) -> bool:
    """"TOTAL", "Sub-total L5", "Level 5 total", "合计", "5F小计". Asked only of a row that gives no size."""
    return _is_summary_label(text) or (isinstance(text, str) and bool(
        _CN_SUMMARY_RE.match(_label_text(text)) or re.fullmatch(r".{1,30}\s(?:sub[\s\-]*)?total\s*[:.]?", _label_text(text), re.I)))


#: the first words of a line with names, dates, addresses and lorries under a list: "Prepared by | Tan", 司机 | 赵六
_SIGNATURE_RE = re.compile(
    r"^(?:prepared|checked|approved|reviewed|verified|issued|signed|signature|sign|received|accepted|acknowledged|inspected|delivered|loaded|driver|contact|tel|phone|"
    r"mobile|hp|fax|e-?mail|attn|attention|name|designation|company|stamp|chop|for\s+and\s+on\s+behalf|address|deliver(?:y|ed)?\s+(?:to|address|date|time|order|by)|"
    r"site\s+address|ship\s+to|consignee|shipper|vehicle|lorry|truck|trailer|container\s+no|seal\s+no|do\s+no|date|time|cc|q\.?c|q\.?a)(?![a-z])|"
    r"^(?:编制|制表|制单|填表|审核|审批|批准|复核|校对|核对|经办|日期|时间|签字|签名|签收|盖章|公章|发货|收货|送货|提货|承运|司机|驾驶员|车牌|车号|电话|联系|手机|地址|项目经理|负责人|质检|检验|监理|仓管|保管|客户|单位名称)", re.I)


#: "No. of A-frames | 7", 回收架 | 7个 under a list
_EQUIPMENT_LINE_RE = re.compile(r"(?:(?:no|nos|number|qty)\.?\s*(?:of\s+)?)?(?:a[\s-]?frames?|stillages?|racks?|crates?|pallets?)|packing|packaging|"
                                r"(?:(?:回收|周转|运输|[钢铁木])架|木箱|托盘)(?:数量?)?|包装", re.I)


def _first_words(row: Dict[str, Any]) -> str:
    """The first text of a row, from the left; a number before it (the 1 of a numbered note) is passed over."""
    return next((_label_text(v) for v in row.values() if isinstance(v, str) and _written(v) and re.search(r"[^\W\d_]", v)), "")


def _footer_kind(row: Dict[str, Any]) -> str:
    """"signature" for a line with names, a date or a lorry number, "note" for one that begins as a note or counts the
    A-frames, "" for any other. The first words of the row say it: they stand where the serial number or the mark of a
    panel would be."""
    first = _first_words(row)
    if re.match(r"[A-Za-z]{1,5}[-_.]?\d", first):
        return ""                       # CC-01, HP-02, QC3: a mark, no "cc:" and no phone
    if _SIGNATURE_RE.match(first):
        return "signature"
    return "note" if _NOTE_RE.match(first) or re.fullmatch(r"[^\d]{1,20}[:：]", first) or _EQUIPMENT_LINE_RE.fullmatch(first) else ""


def _looks_like_a_mark(text: str, shapes: set, kept_headings: bool) -> bool:
    text = text.strip()
    if _NOTE_RE.match(text) or (_HEADING_RE.match(text) and not kept_headings):
        return False
    return _mark_shape(text) in shapes or bool(re.fullmatch(r"[^\W_][\w\-./()]{0,23}", text) and re.search(r"\d", text)
                                               and re.search(r"[^\W\d_]", text))


def _implausible(L: float, W: float, H: float, kg: float, *, thickness: Optional[str]) -> Optional[Tuple[str, str, float, str, str]]:
    """(code, field, value, English, Chinese) when the sizes or the weight cannot be a piece, else None. ``thickness``
    is the size that came from a depth / thickness column: that one may be thin, a face may not."""
    sizes = {"length_mm": L, "width_mm": W, "height_mm": H}
    shown = " x ".join(_plain(x) for x in sorted((L, W, H), reverse=True))
    metres = ("Are the sizes in metres? Then write the unit in the header, for example 'Length (m)', or in the cell, for example '4.2 m'.",
              "尺寸是不是按米填的？请在表头写明单位，例如“长(m)”，或在格子里写“4.2 m”。")
    for key, mm in sizes.items():
        least = MIN_LENGTH_MM if key == "length_mm" else MIN_FACE_MM if thickness else 0.0
        if (key != thickness and mm < least) or max(sizes.values()) < MIN_LENGTH_MM:
            en, zh = _FIELD_WORDS[key]
            return ("implausible_size", key, mm, f"the {en} is read as {_plain(mm)} mm, which is too small for a panel. " + metres[0],
                    f"{zh}读成了 {_plain(mm)} mm，太小，不像一块板。" + metres[1])
        if mm > MAX_SIZE_MM:
            en, zh = _FIELD_WORDS[key]
            return ("implausible_size", key, mm, f"the {en} is read as {_plain(mm)} mm, more than 30 m. Check the number and its unit.",
                    f"{zh}读成了 {_plain(mm)} mm，超过 30 米。请核对数字和单位。")
    if thickness and sizes[thickness] > max(mm for key, mm in sizes.items() if key != thickness):
        mm = sizes[thickness]
        return ("implausible_size", thickness, mm, f"the thickness is read as {_plain(mm)} mm, more than the other two sizes. Check the number and its unit.",
                f"厚度读成了 {_plain(mm)} mm，比另外两个尺寸还大。请核对数字和单位。")
    if kg <= 0:
        return None
    thin, mid, long = sorted(sizes.values())
    if thin <= 0.4 * mid:
        figure, (low, high), per = kg / (long * mid / 1e6), PANEL_KG_PER_M2, "kg/m2"
    else:
        figure, (low, high), per = kg / (long * mid * thin / 1e9), PIECE_KG_PER_M3, "kg/m3"
    if low <= figure <= high:
        return None
    if figure < low:
        tonnes = low <= figure * 1000.0 <= high
        return ("implausible_weight", "weight", kg,
                f"the weight is read as {_plain(kg)} kg for one piece of {shown} mm. That is too light. "
                + ("Is the weight in tonnes? Then write the unit in the header, for example 'Unit Wt (t)', or in the cell, for example '0.45 t'."
                   if tonnes else "Check the weight and its unit."),
                f"单件重量读成了 {_plain(kg)} kg，尺寸是 {shown} mm，太轻了。"
                + ("重量是不是按吨填的？请在表头写明单位，例如“单重(t)”，或在格子里写“0.45 t”。" if tonnes else "请核对重量和单位。"))
    return ("implausible_weight", "weight", kg,
            f"the weight is read as {_plain(kg)} kg for one piece of {shown} mm. That is too heavy ({_plain(round(figure, 0))} {per}). "
            "Check the weight, its unit, and that it is the weight of one piece.",
            f"单件重量读成了 {_plain(kg)} kg，尺寸是 {shown} mm，太重了（{_plain(round(figure, 0))} {per}）。请核对重量、单位，以及它是不是单件重量。")


# ---------------------------------------------------------------------------------------------------------
# columns that the headers leave open: the cells settle them, or a person does

class _Columns:
    """Which column gives which field, after a look at the cells. ``said``: a choice between columns that the list itself
    settles, told with the reading; ``asked``: a choice that it does not settle, a question that stops the plan."""

    def __init__(self) -> None:
        self.colmap: Dict[str, str] = {}
        self.sizes_in: Optional[str] = None     # the column whose cells hold all sizes, also when it is the name as well
        self.third: Optional[str] = None        # a thickness column beside a column of sizes, for cells with two sizes only
        self.face_in: Optional[str] = None      # a column whose cells hold two sizes although its header does not name them
        self.adds_parts: List[str] = []         # the weights of the glass, the frame ... that a total weight adds up
        self.open_total: Optional[str] = None   # "Total panel weight" whose figures may be of one panel or of the row
        self.weighed_parts: List[str] = []      # columns with the weight of the glass or the frame
        self.packs = False                      # the list counts crates or cartons: the package is the piece
        self.product: Optional[Tuple[str, str, str]] = None         # (its name, "Qty/crate", "No. of crates"): the pieces are their product
        self.said: List[Dict[str, Any]] = []
        self.asked: List[Dict[str, Any]] = []

    def say(self, code: str, used: str, left: Sequence[str], why: Tuple[str, str] = ("", ""), check: bool = False) -> None:
        """``check``: the figures may be wrong although the list was read, so a person compares them with the file."""
        self.said.append({"code": code, "used": used, "left": list(left), "why": why, "check": check})

    def ask(self, code: str, columns: Sequence[str], **more: Any) -> None:
        self.asked.append({"code": code, "columns": list(columns), **more})


def _written(v: Any) -> bool:
    return v is not None and _cell_string(v) not in _NOTHING_WRITTEN


def _cargo_rows(rows: Sequence[Dict[str, Any]], colmap: Dict[str, str]) -> List[Dict[str, Any]]:
    """The rows that look like cargo: a mark or a name (where the list has such a column) that is no total and no note, and
    a figure in another column. Only to compare columns with each other; what is packed is decided row by row later."""
    marks = [h for h, std in colmap.items() if std in ("id", "name", "part_no", "category", "spec")]
    sizes = [h for h, std in colmap.items() if std in _SIZE_KEYS or std == "__dims__" or std.startswith(PAIR_PREFIX)]
    out, floors = [], []
    for r in _checked(rows):
        if not r:
            continue
        named = [r.get(h) for h in marks if _written(r.get(h))]
        if marks and not named or any(isinstance(v, str) and (_reads_as_total(v) or _NOTE_RE.match(v.strip())) for v in r.values()) or (
                _footer_kind(r) and sum(1 for h in sizes if _written(r.get(h))) < 2):
            continue
        if any(h not in marks and v is not None and re.search(r"\d", str(v)) for h, v in r.items()):
            # "L5 | 17" is the sum of a floor, unless all marks of the list look like that
            floor = named and all(_HEADING_RE.match(str(v).strip()) for v in named) and not any(_written(r.get(h)) for h in sizes)
            (floors if floor else out).append(r)
    return out or floors


def _alike(a: Sequence[Optional[float]], b: Sequence[Optional[float]], slack: float = 0.0) -> bool:
    """The same figures in every row; a cell that is empty in one column only is a difference."""
    return all((x is None) == (y is None) and (x is None or y is None or abs(x - y) <= slack * max(abs(x), abs(y)) + 1e-9) for x, y in zip(a, b))


def _is_serial(numbers: Sequence[int]) -> bool:
    """1, 2, 3; 10, 20, 30; 101, 102, 103, 104: numbers that count the rows. "4, 5" in a list of two rows may be pieces."""
    steps = {b - a for a, b in zip(numbers, numbers[1:])}
    return len(steps) == 1 and (steps == {1} and (numbers[0] in (0, 1) or len(numbers) > 3) or steps <= {5, 10, 100} and numbers[0] in steps)


_LETTERED_SIZE_RE = re.compile(rf"\(?({_SIGN_RE})?\)?\s*[:=]?\s*(\d[\d.,]*\s*(?:mm|cm|m|in|ft|\"|')?)\s*\(?({_SIGN_RE})?\)?")


def _lettered_sizes(v: Any) -> Tuple[Any, Tuple[str, ...]]:
    """"W1500 x H3900 x D200", "1500(W) x 3900(H)", 宽1500×高3900×厚200 -> (the sizes alone, what the letters say they are).
    Any other cell comes back as it is."""
    if not isinstance(v, str) or len(v) > _LONG_TEXT or not re.search(r"[x×*✕]", v, re.I) or not re.search(rf"\d\s*\(?{_SIGN_RE}|{_SIGN_RE}\)?\s*[:=]?\s*\d", v, re.I):
        return v, ()
    parts = [p.strip() for p in re.split(r"[x×*✕]", _cell_string(str(v)))]
    parts[0] = re.sub(r"^.*[\s,;:](?=\(?[^\s\d]{0,9}\d[^\s]*$)", "", parts[0])            # a type before the sizes
    found = [_LETTERED_SIZE_RE.fullmatch(p) for p in parts]
    if len(parts) not in (2, 3) or not all(found) or any(bool(m.group(1)) == bool(m.group(3)) for m in found if m):
        return v, ()
    signs = tuple(_SIZE_SIGN[m.group(1) or m.group(3)] for m in found if m)
    if len(set(signs)) < len(signs):
        return v, ()
    return type(v)(" x ".join(m.group(2).strip() for m in found if m)), signs


def _joined_sizes(v: Any) -> int:
    """How many numbers the cell joins with x, × or *: 3 for "1500*3600*180", 2 for "1500 x 3600", 0 for any other cell."""
    if v is None or isinstance(v, (int, float)) or len(str(v)) > _LONG_TEXT:
        return 0
    v, _signs = _lettered_sizes(v)
    text = _cell_string(v) if isinstance(v, _DecimalComma) else re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _cell_string(v))
    return max((len(re.findall(r"\d+(?:\.\d+)?", m.group(0))) for m in _SIZE_CHAIN_RE.finditer(text) if "/" not in m.group(0)), default=0)


#: a header that is only a word for a sum: used as the quantity when its cells are the sum of other columns
_BARE_TOTAL_RE = re.compile(r"(?:grand\s*|sub\s*)?totals?|ttl|sum|overall|合计|总计|共计|总")
#: a header that says only what became of the pieces: with whole numbers under it and a "Qty" beside it, a quantity as well
_STATE_HEADERS = (
    ("order", re.compile(r"ordered|(?:total\s+)?required|reqd|needed|已?订货|需求|计划")),
    ("ship", re.compile(r"delivered|shipped|dispatched|despatched|sent|loaded|packed|(?:to\s+(?:ship|deliver|pack|load))|this\s+(?:shipment|delivery|batch|lot|time)|(?:ship|pack|load)\s+now|"
                        r"本[次批](?:发货|出货|送货|装柜|装车)?|(?:本次)?(?:发货|出货|送货)|已[发装]货?|实发")),
    ("rest", re.compile(r"balance|bal|remaining|outstanding|pending|installed|received|in\s+stock|spares?|previous(?:ly)?(?:\s+(?:shipped|delivered|sent))?|(?:shipped|delivered|sent)?\s*to\s+date|"
                        r"余量?|剩余|未发货?|库存|累计(?:发货)?|备用|备件")),
)


def _state_of(raw: Any) -> Optional[str]:
    """"order", "ship" or "rest" for a header like "Delivered" or "Balance (nos)", else None."""
    low = re.sub(r"\s*\((?:nos?|pcs|ea|件|块)\)", "", _plain_header(raw)).strip()
    return next((kind for kind, rx in _STATE_HEADERS if rx.fullmatch(low)), None)


#: a header that is only a level or a zone ("L5", "5F", "Tower A"): with whole numbers under it, the pieces of that level
_LEVEL_HEADER_RE = re.compile(r"(?:l|lvl|level|fl|flr|floor|storey|zone|tower|block|blk|phase|b)\s*[-.#]?\s*(?:\d+|[a-z])|\d+\s*/?\s*f|\d+\s*[层楼区栋段]|[a-z甲乙丙丁]\s*[区栋座]|"
                              r"(?:east|west|north|south|roof|podium)(?:\s+(?:elevation|side))?|[东南西北]立面|裙楼|塔楼|屋面")


def _settle_name(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]]) -> None:
    """"Item | Description": an Item column that only counts 1, 2, 3 is a line number, and the description is the name
    (the panels were called 1 and 2, and a crate of brackets was stood on its edge as a panel). One that holds marks
    ("CW-01") is the mark. An Item column with words in it stays the name."""
    names = found.get("name") or []
    if not names or _norm_header(names[0][1]) not in ("item", "items", "article"):
        return
    item, others = names[0], names[1:]
    cells = [_cell_string(r.get(item[1])) for r in cargo if _written(r.get(item[1]))]
    numbers = bool(cells) and all(re.fullmatch(r"\d+(?:[.\-]\d+)*\.?", c) for c in cells)
    marks = bool(cells) and all(re.search(r"\d", c) and re.fullmatch(r"[^\W_][\w\-./()]{0,23}", c) for c in cells)
    if not (numbers or marks) or not (others or found.get("id") or found.get("part_no")):
        return
    found["name"] = others
    if others and not found.get("id"):
        found["id"] = [item]
    if not others:
        del found["name"]           # the mark beside the line number is the name


#: a column that a quantity is multiplied by for something else than pieces: "Qty | Unit price | Total"
_NO_MULTIPLIER_RE = re.compile(r"(?<![a-z])(?:price|cost|rate|value|usd|sgd|eur|rmb|s?\$|weights?|wt|wgt|mass|kgs?|areas?|m2|sqm|volumes?|m3|cbm|hours?|glass|panes?|"
                               r"brackets?)(?![a-z])|[价元重]|面积|体积|金额|工时|玻璃|支座")


def _factors_of(total: Sequence[Optional[float]], columns: Dict[str, List[Optional[float]]]) -> Optional[Tuple[str, str]]:
    """The two columns whose product is the total in every row: 96 = "Qty" 8 x "Floors" 12. One row at least must need both."""
    if not total or not all(total):
        return None
    full = {h: numbers for h, numbers in columns.items() if all(numbers)}
    pairs = [(a, b) for a in full for b in full if a != b and all(t == x * y for t, x, y in zip(total, full[a], full[b]))
             and any((x or 0) > 1 and (y or 0) > 1 for x, y in zip(full[a], full[b]))]
    return min(pairs, key=lambda p: (_count_header(p[0]) is None, bool(_count_header(p[1])) and not _TIMES_RE.fullmatch(_plain_header(p[1]))), default=None)


def _pieces_in_packs(row: Dict[str, Any], product: Tuple[str, str, str]) -> Any:
    """Pieces in one crate x crates of a row: 4 x 6 = 24. A cell that is empty or no number stays what it is, so the row
    is asked about; nothing in both cells is nothing."""
    cells = [row.get(h) for h in product[1:]]
    read = [_quantity_cell(c, k == 1) for k, c in enumerate(cells)]
    if all(state in ("ok", "zero") for state, _n in read):
        return read[0][1] * read[1][1]
    return next((c for c, (state, _n) in zip(cells, read) if state == "invalid"), None)


def _with_product(rows: Iterable[Dict[str, Any]], product: Optional[Tuple[str, str, str]]) -> List[Dict[str, Any]]:
    return [{**r, product[0]: _pieces_in_packs(r, product)} if r else r for r in rows] if product else list(rows)


def _settle_mark(found: Dict[str, List[Tuple[int, str]]], headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: _Columns) -> None:
    """The column that names the pieces, when no header is known for it or the one that is only counts the rows. "序号 | 编号":
    编号 is the mark. "Item | Unit Type", "Type | Description" with the same description in every row: the type. Where no header
    says it, and exactly one column is left with a short text in every row, that one holds the marks. Said each time."""
    if not cargo:
        return

    def cells(h: str) -> List[str]:
        return [_cell_string(r.get(h)) if _written(r.get(h)) else "" for r in cargo]

    def counts_rows(h: str) -> bool:
        numbers = [int(float(x)) for x in cells(h) if re.fullmatch(r"\d+(?:\.0)?", x)]             # 1, 2, 3; 101, 102, 103 are the person's own numbers
        return len(numbers) == sum(1 for x in cells(h) if x) and (not numbers or numbers[0] in (0, 1) and all(b - a == 1 for a, b in zip(numbers, numbers[1:])))

    ids, names = [h for _o, h in found.get("id") or []], [h for _o, h in found.get("name") or []]
    known = ids[0] if ids and not (_norm_header(ids[0]) in _SERIAL_KEYS or counts_rows(ids[0]) and len(cargo) > 1 and _mark_header(ids[0]) < 5) else None
    if known:
        return
    if found.get("part_no"):
        if ids and len({x for x in cells(found["part_no"][0][1]) if re.search(r"[^\W\d_]", x)}) >= 0.5 * len(cargo):
            found.pop("id")                 # "序号 | 图号 | 名称": the drawing number names the piece, 1, 2, 3 does not
        return
    name = names[0] if names and not counts_rows(names[0]) else None
    used = {items[0][1] for std, items in found.items() if items and (std == "quantity" or _is_measure(std))}

    def short(x: str) -> bool:
        return len(x) <= 40 and bool(re.search(r"\w", x)) and not re.fullmatch(r"\d{4}-\d\d-\d\d.*", x) and _joined_sizes(x) < 2

    def likely(h: str) -> int:
        """The score of the header when its cells can be marks, else 0."""
        rank = _mark_header(h)
        written = [x for x in cells(h) if x] if rank and h not in used and h not in (name, *ids) else []
        if not written or not cells(h)[0] or not all(map(short, written)) or counts_rows(h) and len(cargo) > 1:
            return 0
        different = len(set(written))
        if (ids or names) and not name and different < max(2, 0.5 * len(cargo)) and len(cargo) > 1:
            return 0                    # CW, CW, CW beside 1, 2, 3: the number tells the rows apart, the type does not
        if rank < 4 and (len(written) < len(cargo) or rank == 1 and different < len(cargo) or all(_unit_kind(x) for x in written)):
            return 0
        return rank if not name or different > len(set(cells(name))) and different >= 0.5 * len(cargo) and all(re.search(r"\d", x) for x in written) else 0

    ranked = sorted((h for h in headers if h and likely(h)), key=lambda h: (-likely(h), -len(set(cells(h))), list(headers).index(h)))
    mark = ranked[0] if ranked else None
    if not mark and not name and not found.get("category") and not found.get("spec"):
        left = [h for h in headers if h and h not in used and h not in ids
                and all(x and short(x) and re.search(r"[^\W\d_]", x) for x in cells(h)) and not all(_unit_kind(x) for x in cells(h))]
        says_other = _count_header(left[0]) or _field_of(left[0]) or _NO_MARK_HEADER_RE.search(_plain_header(left[0])) if len(left) == 1 else True
        mark = left[0] if not says_other else None
    if not mark:
        return
    for std in [k for k, items in found.items() if any(h == mark for _o, h in items) or k == "name" and not name]:
        found[std] = [(o, h) for o, h in found[std] if h != mark and not (std == "name" and not name)]
        if not found[std]:
            del found[std]
    found["id"] = [(list(headers).index(mark), mark)]
    out.say("mark_column_used", mark, [])


#: a column of texts that is no mark even when it is the only one: where and when the panels go, how they look
_NO_MARK_HEADER_RE = re.compile(r"(?<![a-z])(?:floors?|levels?|lvl|storeys?|zones?|areas?|towers?|blocks?|grids?|elevations?|locations?|facing|dates?|status|remarks?|notes?|"
                                r"comments?|colou?rs?|finish|delivery|shipment|batch|lot|trips?|trucks?|lorr(?:y|ies)|hand|contents?|project|supplier|rev(?:ision)?)(?![a-z])|"
                                r"楼|层|区|栋|轴|立面|位置|日期|状态|备注|说明|颜色|表面|批|车|项目|工程|供应商|厂家")


def _settle_quantity(found: Dict[str, List[Tuple[int, str]]], headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: _Columns,
                     unit: Tuple[str, str] = ("", "")) -> None:
    """The one column that counts the pieces to pack. A total goes before the pieces of one floor, a plain "Qty" before
    the ordered ones; ordered, delivered and remaining pieces, or two columns that both say "quantity", go to a person.
    What a "Total" counts is seen from the figures: 96 = Qty 8 x Floors 12 in every row, or L5 + L6; a "Total" that no
    other column explains is a second quantity, and a question.
    ``unit``: (the unit column that says the quantity is in packages, its word), for the sentence about it."""
    counts: Dict[str, Tuple[int, str, bool]] = {}
    for order, h in enumerate(headers):
        kind = _count_header(h) if h and not _PLACED_RE.search(h) else None
        if kind:
            counts[h] = (order, *kind)
    if any(counts[h][2] for h in counts):
        for order, h in enumerate(headers):
            kind = _state_of(h) if h and h not in counts else None
            read = [_quantity_cell(r.get(h)) for r in cargo if _written(r.get(h))] if kind else []
            if kind and read and all(state in ("ok", "zero") for state, _n in read) and any(n for _state, n in read):
                counts[h] = (order, kind, True)         # "Qty | Delivered | Balance"
    if any(re.match(r"[二三四五六七八九十]层", _plain_header(h)) for h in counts):       # 一层数量 | 二层数量: the first floor, not "one floor"
        counts = {h: (order, "level", sure) if _plain_header(h).startswith("一层") else (order, kind, sure) for h, (order, kind, sure) in counts.items()}
    cells = {h: [_quantity_cell(r.get(h), counts[h][1] == "pack") for r in cargo] for h in counts}
    numbers = {h: [float(n) if state in ("ok", "zero") else None for state, n in cells[h]] for h in counts}
    holds = {h: sum(1 for x in numbers[h] if x is not None) for h in counts}

    def use(h: str) -> None:
        found["quantity"] = [(counts[h][0], h)]

    if out.packs:
        boxes = [h for h in counts if counts[h][1] == "pack" and holds[h]]
        goods = [h for h in counts if counts[h][2] and counts[h][1] in ("plain", "own", "total") and holds[h]]
        if boxes or goods:
            use((boxes or goods)[0])
            if any(not _alike(numbers[(boxes or goods)[0]], numbers[h]) for h in (boxes or goods)[1:]):
                out.ask("several_quantity_columns", boxes or goods, parts=False)            # cartons and pallets
            else:
                out.say("packages_are_pieces", (boxes or goods)[0], [h for h in goods if boxes and not _alike(numbers[h], numbers[boxes[0]])], unit)
            return
    main = [h for h in counts if counts[h][2] and counts[h][1] not in ("per", "part", "pack")]
    in_one, packages = [h for h in counts if _per_pack(h) and holds[h]], [h for h in counts if counts[h][1] == "pack" and holds[h]]
    if len(in_one) == len(packages) == 1 and not any(holds[h] for h in main) and not any(
            _BARE_TOTAL_RE.fullmatch(_plain_header(h)) and any(_quantity_cell(r.get(h))[1] for r in cargo if _written(r.get(h))) for h in headers if h):
        out.product = (f"{in_one[0]} x {packages[0]}", in_one[0], packages[0])
        found["quantity"] = [(counts[in_one[0]][0], out.product[0])]
        out.say("quantity_is_product", out.product[0], [in_one[0], packages[0]])
        return
    if len(main) > 1 and any(holds[h] for h in main):
        main = [h for h in main if holds[h]]
    if not main and counts.get(found["quantity"][0][1] if found.get("quantity") else "", ("", "", ""))[1] == "pack":
        found.pop("quantity")           # "No. of crates" in a list of panels
    if not main:
        # "Units", "Panels": the header leaves it open. Whole numbers that do not only count the rows are the pieces
        open_ones = [h for h in counts if not counts[h][2] and counts[h][1] not in ("per", "part", "pack") and holds[h] >= 0.8 * max(1, len(cargo))]
        if len(open_ones) == 1 and not _is_serial([int(x) for x in numbers[open_ones[0]] if x is not None]):
            use(open_ones[0])
            out.say("quantity_column_used", open_ones[0], [])
            return
    plain_numbers = {h: [float(n) if state in ("ok", "zero") else None for state, n in (_quantity_cell(r.get(h)) for r in cargo)]
                     for h in headers if h and h not in counts and not _PLACED_RE.search(h) and (_header_field(h) is None or _BARE_TOTAL_RE.fullmatch(_plain_header(h)))}
    levels = [h for h in plain_numbers if _LEVEL_HEADER_RE.fullmatch(_plain_header(h)) and any(plain_numbers[h])]
    bare = next((h for h in plain_numbers if _BARE_TOTAL_RE.fullmatch(_plain_header(h)) and any(plain_numbers[h])), None)

    def adds_up(total: Sequence[Optional[float]], parts: Sequence[str]) -> bool:
        table = {**plain_numbers, **numbers}
        return len(parts) > 1 and any(total) and all(t is not None and abs(sum(table[p][i] or 0.0 for p in parts) - t) < 1e-9 for i, t in enumerate(total))

    if bare and (not main or all(counts[h][1] in ("level", "some", "plain", "own", "rest") for h in main)):
        parts = [h for h in [*main, *levels] if h != bare]
        if adds_up(plain_numbers[bare], parts):         # "L5 Qty | L6 Qty | Total": the sum is written in the list itself
            found["quantity"] = [(list(headers).index(bare), bare)]
            out.say("quantity_column_used", bare, parts, (f"it is the sum of {_and_list(parts)}", f"它是 {_and_list(parts, True)} 之和"))
            return
    if bare and all(x is not None for x in plain_numbers[bare]) and not any(counts[h][1] in ("total", "level", "some") for h in main):
        total = plain_numbers[bare]
        factors = _factors_of(total, {**{h: x for h, x in plain_numbers.items() if h != bare}, **numbers})
        if factors and any(_NO_MULTIPLIER_RE.search(_plain_header(h)) for h in factors):
            factors = bare = None           # "Qty | Unit price | Total": money
        if factors:
            found["quantity"] = [(list(headers).index(bare), bare)]
            times = f"{_cell_words(factors[0])} x {_cell_words(factors[1])}"
            out.say("quantity_column_used", bare, [h for h in main if holds[h]], (f"it is {times} in every row", f"每行都等于 {times}"))
            return
        if bare and len(main) == 1 and not _alike(numbers[main[0]], total) and not _is_weight(found, cargo, total, numbers[main[0]]):
            if _fits_the_weights(found, cargo, total):
                found["quantity"] = [(list(headers).index(bare), bare)]
                out.say("quantity_column_used", bare, main, ("with it the total weights fit", "按它算，总重对得上"))
                return
            if not _fits_the_weights(found, cargo, numbers[main[0]]):
                use(main[0])
                out.ask("several_quantity_columns", [main[0], bare], parts=False)
                return
    if not main:
        return
    main.sort(key=lambda h: (-_COUNT_RANK[counts[h][1]], counts[h][0]))
    first = main[0]
    # "L5 Qty | L6 Qty", "Batch 1 Qty | Batch 2 Qty": each has its own pieces, also when the numbers are the same
    same_kind = [counts[h][1] for h in main if counts[h][1] in ("level", "some", "ship", "rest", "order")] + [re.sub(r"\d+", "#", _plain_header(h)) for h in main if re.search(r"\d", h)]
    if len(set(same_kind)) == len(same_kind) and all(_alike(numbers[first], numbers[h]) for h in main[1:]):
        use(first)
        per = [h for h in counts if counts[h][1] == "per" and holds[h] and not _alike(numbers[first], numbers[h])]
        if per:
            out.say("quantity_column_used", first, per)
        return
    by_weight = [h for h in main if _fits_the_weights(found, cargo, numbers[h])]
    totals = [h for h in main if counts[h][1] == "total"]
    rest = [h for h in main if h not in totals]
    others = [h for h in counts if h != first and holds[h] and counts[h][1] not in ("part", "pack") and not _alike(numbers[first], numbers[h])]
    # the weights are those of the order, and the list also says what is shipped: that is no answer
    if len(by_weight) == 1 and not (counts[by_weight[0]][1] == "order" and any(counts[h][1] in ("ship", "rest") for h in main)):
        use(by_weight[0])
        out.say("quantity_column_used", by_weight[0], [h for h in others + [first] if h != by_weight[0]], ("with it the total weights fit", "按它算，总重对得上"))
        return
    if len(totals) == 1:
        per = [h for h in counts if counts[h][1] == "per" or h in rest]
        times = next((f"{_cell_words(a)} x {_cell_words(b)}" for a in per for b, x in plain_numbers.items() if any(x) and all(
            t is not None and p is not None and y is not None and t == p * y for t, p, y in zip(numbers[first], numbers[a], x))), None)
        if adds_up(numbers[first], rest):
            use(first)
            out.say("quantity_column_used", first, rest, (f"it is the sum of {_and_list(rest)}", f"它是 {_and_list(rest, True)} 之和"))
            return
        if times or {counts[h][1] for h in rest} <= {"plain", "own"}:
            use(first)
            out.say("quantity_column_used", first, others, (f"it is {times}", f"它等于 {times}") if times else ("", ""))
            return
    else:
        plain = [h for h in main if counts[h][1] in ("plain", "own")]
        parts = [h for h in main if h not in plain]
        if len(plain) == 1 and adds_up(numbers[plain[0]], parts) and (
                {counts[h][1] for h in parts} <= {"level", "some"} or len({re.sub(r"\d+", "#", _plain_header(h)) for h in parts}) == 1):
            use(plain[0])           # "Qty = Batch 1 + Batch 2"; "Qty = Shipped + To ship" is no answer
            out.say("quantity_column_used", plain[0], parts, (f"it is the sum of {_and_list(parts)}", f"它是 {_and_list(parts, True)} 之和"))
            return
        if len(plain) == 1 and all(counts[h][1] == "order" for h in main if h != plain[0]):
            use(plain[0])
            out.say("quantity_column_used", plain[0], [h for h in main if h != plain[0]])
            return
    use(first)
    out.ask("several_quantity_columns", main, parts=len({counts[h][1] for h in main}) == 1 and counts[first][1] in ("level", "some", "ship", "rest"))


#: how many times the pieces of the row come: "No. of floors", 层数, "Repeat"; "Floors" may also be where they go
_TIMES_RE = re.compile(r"(?:no|nos|nr|number|num|qty|count)\.?\s*(?:of\s+)?(?:typ(?:ical|\.)?\s*)?(?:floors|flrs|levels|storeys|stories|towers|blocks|buildings|bays|zones)|"
                       r"(?:x|typ(?:ical|\.)?)\s*(?:floors|flrs|levels|storeys|stories|towers|blocks)|(?:floor|storey|level|tower|block)\s+count|times|repeats?|repetitions?|multipliers?|"
                       r"(?:标准|相同|楼)?层(?:层)?数|[楼幢栋]栋?数|倍数|重复(?:次数|层数)?")
_MAYBE_TIMES_RE = re.compile(r"floors|flrs|storeys|stories|towers|blocks|buildings")


def _is_weight(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]], total: Sequence[Optional[float]], pieces: Sequence[Optional[float]]) -> bool:
    """The figures of a bare "Total" are pieces x the weight of one, or the weight of the row again: no number of pieces."""
    return any(_products_fit(total, _kilograms(cargo, u, pieces), pieces) for _o, u in found.get("weight_kg", [])) or any(
        _alike(total, _kilograms(cargo, t, pieces), 0.01) for _o, t in found.get("total_weight_kg", []))


def _settle_floors(found: Dict[str, List[Tuple[int, str]]], headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: _Columns) -> None:
    """"Qty | No. of floors": 4 and 10 are 4 panels or 40, and a plain "Qty" does not say which. Total weights can show that
    all are counted; a quantity that every row can divide by its floors is taken as the total, and that is said. "Floors"
    alone may also be where the panels go: 5, 6, 7 one after the other are floors and no number of them."""
    h = found["quantity"][0][1] if found.get("quantity") else ""
    if not h or (_count_header(h) or ("",))[0] not in ("plain", "own", "order", "ship") or any(x["code"] == "several_quantity_columns" for x in out.asked):
        return
    pieces = [n if state == "ok" else None for state, n in (_quantity_cell(r.get(h)) for r in cargo)]
    for other in headers:
        low = _plain_header(other)
        if not other or not (_TIMES_RE.fullmatch(low) or _MAYBE_TIMES_RE.fullmatch(low)):
            continue
        times = [n if state == "ok" else None for state, n in (_quantity_cell(r.get(other)) for r in cargo)]
        pairs = [(q, x) for q, x in zip(pieces, times) if q and x]
        if not any(x > 1 for _q, x in pairs) or _fits_the_weights(found, cargo, [float(q) if q else None for q in pieces]):
            continue
        floors = sorted({x for _q, x in pairs})
        one_each = _MAYBE_TIMES_RE.fullmatch(low) and len(floors) == len(pairs) > 2 and floors[-1] - floors[0] == len(floors) - 1
        if one_each or all(q % x == 0 for q, x in pairs):
            if not any(x["used"] == h for x in out.said):
                out.say("quantity_column_used", h, [], (f"not multiplied by {_cell_words(other)}", f"没有再乘 {_cell_words(other)}"), check=True)
        else:
            out.ask("quantity_of_one_floor", [h, other])
        return


def _for_one(header: str, numbers: Sequence[Optional[float]], pieces: Optional[Sequence[Optional[float]]]) -> List[Optional[float]]:
    """The figures of a weight column as far as they can be one piece, to guess a unit that nobody wrote: "Total Wt" 57,750 for
    140 panels is 412.5 for one. Read as grams, because no panel weighs 57 tonnes, it did not fit its own unit weight."""
    if not pieces or _weight_says(header) == "one":
        return list(numbers)
    return [n / q if n and q else n for n, q in zip(numbers, pieces)]


def _kilograms(cargo: Sequence[Dict[str, Any]], h: str, pieces: Optional[Sequence[Optional[float]]] = None) -> List[Optional[float]]:
    read = [_measure(r.get(h), _CELL_KG) for r in cargo]
    scale = _infer_weight_scale(h, _for_one(h, [n if state == "ok" and f is None else None for state, n, f in read], pieces))
    return [n * (f or scale) if state == "ok" and n > 0 else None for state, n, f in read]


def _products_fit(total: Sequence[Optional[float]], one: Sequence[Optional[float]], pieces: Sequence[Optional[float]], slack: float = 0.01) -> bool:
    """total = pieces x one in every row that gives all three, and at least one row with more than one piece shows it."""
    rows = [(t, u, q) for t, u, q in zip(total, one, pieces) if t is not None and u is not None and q]
    return any(q > 1 for _t, _u, q in rows) and all(abs(t - q * u) <= slack * t + 0.5 for t, u, q in rows)


def _fits_the_weights(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]], pieces: Sequence[Optional[float]]) -> bool:
    return any(_products_fit(_kilograms(cargo, t, pieces), _kilograms(cargo, u, pieces), pieces, 0.002)
               for _o, u in found.get("weight_kg", []) for _p, t in found.get("total_weight_kg", []))


def _pieces_of(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]]) -> List[Optional[float]]:
    """The number of pieces of each row, 1 in a list without a quantity column."""
    counted = found["quantity"][0][1] if found.get("quantity") else None
    return [float(n) if state == "ok" else None for state, n in (_quantity_cell(r.get(counted)) for r in cargo)] if counted else [1.0] * len(cargo)


def _settle_weight(found: Dict[str, List[Tuple[int, str]]], headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: _Columns) -> None:
    """The weight of one piece and, when the list gives it, of the row. Gross goes before net whatever the spelling; a
    weight of the glass or the frame never goes before the panel's. "Unit Wt | Weight" with Weight = Qty x Unit Wt is the
    weight of the row (it was taken for the weight of one piece). What is not used is always said."""
    ones, rows = [h for _o, h in found.get("weight_kg", [])], [h for _o, h in found.get("total_weight_kg", [])]
    parts = [h for h in headers if h and not _PLACED_RE.search(h) and (_field_of(h) or ("",))[0] in ("weight_kg", "total_weight_kg") and h not in ones + rows]
    twice = any(x.startswith(h + " (column ") for h in ones for x in headers)
    if len(ones) + len(rows) + len(parts) < 2 and not twice or not ones + rows:
        return
    place, of_row = {h: order for order, h in reversed(list(enumerate(headers)))}, []
    pieces = _pieces_of(found, cargo)
    kg = {h: _kilograms(cargo, h, pieces) for h in ones + rows}
    filled = [h for h in ones + rows if any(kg[h])]
    if filled:
        ones, rows = [h for h in ones if h in filled], [h for h in rows if h in filled]
    for h in list(ones):
        for again in [x for x in headers if x.startswith(h + " (column ")]:
            figures = _kilograms(cargo, again, pieces)
            if _products_fit(kg[h], figures, pieces) and not _alike(kg[h], figures, 0.01):
                kg[again], ones[ones.index(h)] = figures, again         # the same header twice: the weight of the row, then of one piece
                rows.append(h)
                break
    for h in list(ones):
        if _ONE_PIECE_RE.search(_plain_header(h)):
            continue
        for other in ones:
            if other == h or h not in ones:
                continue
            pairs = [(a, b, q) for a, b, q in zip(kg[h], kg[other], pieces) if a and b and q]
            gross = _weight_kind(h) != _weight_kind(other) and any(q > 1 for _a, _b, q in pairs) and all(0.95 <= a / (q * b) <= 1.6 for a, b, q in pairs) and not all(
                0.95 <= a / b <= 1.6 for a, b, _q in pairs)
            if gross or _products_fit(kg[h], kg[other], pieces) and not _alike(kg[h], kg[other], 0.01):
                ones.remove(h)          # quantity x the other column: the weight of the row
                rows.append(h)
    for h in list(ones):
        # "N.W. 3,300 | Total Wt 3,460" for 8 panels: the net weight is of the row as well, and no weight of one panel
        if _weight_says(h) != "one" and any(any(q and q > 1 for a, _b, q in zip(kg[h], kg[t], pieces) if a) and all(
                0.8 * b <= a <= 1.005 * b and not (a * (q or 1) <= 1.02 * b and q and q > 1) for a, b, q in zip(kg[h], kg[t], pieces) if a and b) for t in rows):
            ones.remove(h)
            of_row.append(h)
    one = ones[0] if ones else None
    of_the_row = rows
    # "Unit Wt | Total Net Wt | Total Gross Wt": what is loaded is the gross weight, and only the row gives it
    gross = [h for h in rows if _weight_kind(h) > 1] if one and _weight_kind(one) < 2 else []
    if gross and all(b * q < a <= 1.6 * b * q for a, b, q in zip(kg[gross[0]], kg[one or ""], pieces) if a and b and q):
        one, of_the_row = None, gross
    if one:
        fits = [h for h in rows if _products_fit(kg[h], kg[one], pieces) or _alike(kg[h], kg[one], 0.01)]
        # a total that is the net weight of the row says nothing about the gross weight that is used
        of_the_row = fits or [h for h in rows if _weight_kind(h) * _weight_kind(one) >= 0 and not any(_products_fit(kg[h], kg[o], pieces) for o in ones[1:])]
    row = max(of_the_row, key=lambda h: (_weight_kind(h), -place[h])) if of_the_row else None
    for std, h in (("weight_kg", one), ("total_weight_kg", row)):
        if h:
            found[std] = [(place[h], h)]
        else:
            found.pop(std, None)
    left = [h for h in headers if h in {*kg, *parts} and h not in (one, row)]
    out.weighed_parts = parts
    pieced = [_kilograms(cargo, h, pieces) for h in parts]
    basis = _weight_kind(row or str(one))
    other_kind = any(abs(_weight_kind(h)) > 1 and _weight_kind(h) * basis <= 0 for h in left if h not in parts)     # gross was chosen, or net
    if row and not one and len(parts) > 1 and any(q and q > 1 for q in pieces) and any(kg[row]) and all(
            t is not None and abs(sum(x or 0.0 for x in xs) - t) <= 0.01 * t + 0.5 for t, *xs in zip(kg[row], *pieced)):
        out.adds_parts = parts          # "Glass 300 | Frame 150 | Total 450": the total of one panel, or of the row?
    if one and len(ones) > 1 and _rank("weight_kg", ones[1]) == _rank("weight_kg", one) and not _alike(kg[ones[1]], kg[one], 0.005):
        out.ask("several_weight_columns", [h for h in ones if _rank("weight_kg", h) == _rank("weight_kg", one) and (h == one or not _alike(kg[h], kg[one], 0.005))])
    elif left or one and row and _weight_says(row) != "row":
        out.say("weight_column_used", one or str(row), left, (str(row or "") if one and row and _weight_says(row) != "row" else "", "" if one else "row"), check=other_kind)


_SIZE_WORD_OF = {"length_mm": ("length", "长"), "width_mm": ("width", "宽"), "height_mm": ("height", "高"), THIRD_DIM: ("thickness", "厚"),
                 THICKNESS: ("thickness", "厚"), BREADTH: ("width", "宽"), "__dims__": ("size", "尺寸")}


def _millimetres(cargo: Sequence[Dict[str, Any]], h: str) -> List[Optional[float]]:
    read = [_measure(r.get(h), _CELL_MM) for r in cargo]
    scale = _infer_length_scale(h, [n if state == "ok" and f is None else None for state, n, f in read])
    return [n * (f or scale) if state == "ok" and n > 0 else None for state, n, f in read]


def _settle_sizes(found: Dict[str, List[Tuple[int, str]]], headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: _Columns) -> None:
    """Two columns for the same size, and a size that its header does not announce. When nearly every cell of a column joins
    three numbers with x, × or *, it holds the size whatever stands above it (规格, 规格型号, a description); with two numbers
    it is the face of the panel and the thickness column gives the third."""
    third_h = next((found[k][0][1] for k in (THIRD_DIM, THICKNESS) if found.get(k)), None)
    face_h = next((found[std][0][1] for std in found if std == PAIR_PREFIX + "width_mm:height_mm" or std == PAIR_PREFIX + "height_mm:width_mm"), None)
    if cargo and face_h and third_h and found.get("length_mm"):
        faces = [_sizes_of(r.get(face_h), 2) for r in cargo]
        scale = _infer_length_scale(face_h, [x for pair, own in faces if pair and not own for x in pair])
        sides = [[pair[k] * (own[k] if own else scale) if pair else None for pair, own in faces] for k in (0, 1)]
        if any(_alike(_millimetres(cargo, found["length_mm"][0][1]), side, 0.01) for side in sides if any(side)):
            found.pop("length_mm")
    if cargo and found.get("width_mm") and found.get("height_mm"):
        wide, high = (_millimetres(cargo, found[k][0][1]) for k in ("width_mm", "height_mm"))
        if found.get("length_mm") and third_h:
            long = _millimetres(cargo, found["length_mm"][0][1])
            if any(long) and (_alike(long, high, 0.01) or _alike(long, wide, 0.01)):
                found.pop("length_mm")              # "Width | Height | Depth" and the height once more as "Length (m)"
        depth = third_h or (found["length_mm"][0][1] if found.get("length_mm") else None)
        if depth and all(w and h and d for w, h, d in zip(wide, high, _millimetres(cargo, depth))):
            for std in [k for k in found if k == "__dims__" or k.startswith(PAIR_PREFIX)]:
                found.pop(std)                      # "Width | Height | Depth | Nominal size": the depth was not read
    for std in ("length_mm", "width_mm", "height_mm", THIRD_DIM, THICKNESS):
        columns = [h for _o, h in found.get(std, [])]
        if len(columns) < 2:
            continue
        mm = {h: _millimetres(cargo, h) for h in columns}
        filled = [h for h in columns if any(mm[h])] or columns
        first = filled[0]
        found[std] = [(order, h) for order, h in found[std] if h == first]
        # "Width 1 | Width 2" are the two legs of a corner panel, also when they are equal
        numbered = [re.sub(r"\d+", "#", _plain_header(h)) for h in filled if re.search(r"\d", re.sub(r"\([^)]*\)", "", _plain_header(h)))]
        other = [h for h in filled[1:] if len(set(numbered)) < len(numbered) or not _alike(mm[h], mm[first], 0.01)]
        if not other:
            continue
        depth_first = std == THIRD_DIM and "depth" in _plain_header(first) and not any("depth" in _plain_header(h) for h in other)
        if depth_first or _rank(std, first) > _rank(std, other[0]):
            out.say("size_column_used", first, other, _SIZE_WORD_OF[std])
        else:
            out.ask("several_size_columns", [first, *other], word=_SIZE_WORD_OF[std], differ=not all(_alike(mm[h], mm[first], 0.01) for h in other))

    def share(h: str, n: int) -> float:
        """The part of the written cells of a column that join n numbers, 0 when most rows leave it empty."""
        cells = [r.get(h) for r in cargo if _written(r.get(h))]
        return sum(1 for c in cells if _joined_sizes(c) == n) / len(cells) if cells and len(cells) >= 0.8 * len(cargo) else 0.0

    single = [k for k in ("length_mm", "width_mm", "height_mm") if found.get(k)]
    third = next((found[k][0] for k in (THIRD_DIM, THICKNESS) if found.get(k)), None)
    paired = next((std for std in found if std.startswith(PAIR_PREFIX)), None)
    sizes = found.get("__dims__") or []
    if len(sizes) > 1:
        best = [x for x in sizes if share(x[1], 3) >= 0.8 or share(x[1], 2) >= 0.8] or sizes
        sizes = found["__dims__"] = best[:1]
        out_of = [h for _o, h in best[1:] if h != sizes[0][1] and any(str(r.get(h)) != str(r.get(sizes[0][1])) for r in cargo)]
        if out_of and _rank("__dims__", sizes[0][1]) > _rank("__dims__", out_of[0]):
            out.say("size_column_used", sizes[0][1], out_of, _SIZE_WORD_OF["__dims__"])
        elif out_of:
            out.ask("several_size_columns", [sizes[0][1], *out_of], word=_SIZE_WORD_OF["__dims__"], differ=True)
    if not cargo:
        return
    if sizes and paired and share(sizes[0][1], 3) < 0.8:
        found.pop("__dims__")               # "W x H | Size" with a type in the size column
        sizes = []
    if (not sizes or not any(share(sizes[0][1], n) for n in (2, 3))) and not paired and len(single) < 2:
        busy = {h for std in ("quantity", "weight_kg", "total_weight_kg", *single) for _o, h in found.get(std, [])}
        order = {h: n for n, h in enumerate(headers)}
        role = {h: std for std, items in found.items() for _o, h in items[:1]}
        ranked = sorted((h for h in order if h and h not in busy and _owner(h) not in (("part",) if out.packs else ("part", "pack"))), key=lambda h: ({"spec": 0, "note": 2, "category": 2, "part_no": 3, "name": 4, "id": 5}.get(role.get(h, ""), 1), order[h]))
        for n in (3, 2, 0):                     # 0: some cells with two sizes and some with three, beside a thickness column
            holder = next((h for h in ranked if (share(h, n) if n else share(h, 2) + share(h, 3)) >= 0.8), None)
            if not holder or single and n == 3 or n == 0 and not third:
                continue
            if role.get(holder) in ("name", "id", "part_no"):
                if n != 3:
                    continue                # "Panel 1500x3600" as the only text: the name keeps it, a person gives the sizes
                found.pop("__dims__", None)
                sizes, out.sizes_in = [], holder
            else:
                for std, items in list(found.items()):
                    if any(h == holder for _o, h in items):
                        found.pop(std)
                sizes = found["__dims__"] = [(order[holder], holder)]
            if (_field_of(holder) or ("",))[0] != "__dims__":
                out.say("size_by_cells", holder, [])
            break
    if sizes:
        out.sizes_in = sizes[0][1]
        out.third = third[1] if third else None
        if share(out.sizes_in, 2) >= 0.8:           # the face of the panel in one cell
            free = [k for k in ("width_mm", "height_mm", "length_mm") if k not in single]
            if len(free) >= 2:
                found.pop("__dims__")
                found[PAIR_PREFIX + ":".join(free[:2])] = sizes
                out.sizes_in, out.third, out.face_in = None, None, sizes[0][1]


def _faces(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]], sizes_in: Optional[str]) -> List[Tuple[float, float]]:
    """(face in m2, thickness in mm) of each row as far as its columns give them; 0 where they do not."""
    lists = [_millimetres(cargo, found[std][0][1]) for std in (*_SIZE_KEYS, THIRD_DIM, THICKNESS, BREADTH) if found.get(std)]
    joined = [(found[std][0][1], 2) for std in found if std.startswith(PAIR_PREFIX)] + ([(sizes_in, 3)] if sizes_in else [])
    for h, n in joined:
        read = [_sizes_of(r.get(h), n) for r in cargo]
        scale = _infer_length_scale(h, [x for numbers, own in read if numbers and not own for x in numbers])
        lists += [[numbers[k] * (own[k] if own else scale) if numbers else None for numbers, own in read] for k in range(n)]
    out = []
    for sizes in zip(*lists) if lists else [()] * len(cargo):
        written = sorted((x for x in sizes if x), reverse=True)
        out.append((written[0] * written[1] / 1e6 if len(written) > 1 else 0.0, written[2] if len(written) > 2 else 0.0))
    return out


#: what a facade panel weighs per m2 of its face: louvres and thin cladding at the lower end, stone and glass with a heavy
#: frame at the upper one. Outside it a figure is not wrong, but it is worth a look.
ORDINARY_KG_PER_M2 = (10.0, 400.0)
STONE_KG_PER_M3 = 2800.0


def _ordinary_weight(kg: float, area: float, thin: float) -> bool:
    """Whether one panel may weigh that much. A sheet and a cassette folded from it are lighter than 10 kg/m2, and count
    when they are as thin as such a thing is; heavier than steel is nothing."""
    per_m2 = kg / area
    density = per_m2 / (thin / 1000.0) if thin else 0.0
    if density > 8000.0:
        return False
    return ORDINARY_KG_PER_M2[0] <= per_m2 <= ORDINARY_KG_PER_M2[1] or per_m2 < ORDINARY_KG_PER_M2[0] and (density >= 600.0 or per_m2 >= 4.0 and 0 < thin <= 80.0)


def _settle_total_of_one(found: Dict[str, List[Tuple[int, str]]], cargo: Sequence[Dict[str, Any]], out: _Columns) -> None:
    """"Total panel weight (kg)" 412.5 with 8 panels of 1500 x 3900 mm: 71 kg/m2 for one panel, and 9 kg/m2 when it is
    shared among the eight. Where only one reading gives every row an ordinary weight it is used and said; where both do,
    a person says it (unless the total row of the list does)."""
    if not found.get("total_weight_kg") or found.get("weight_kg") or not _total_of_one(found["total_weight_kg"][0][1]):
        return
    order, h = found["total_weight_kg"][0]
    pieces = _pieces_of(found, cargo)
    rows = [(kg, q, area, thin) for kg, q, (area, thin) in zip(_kilograms(cargo, h, pieces), pieces, _faces(found, cargo, out.sizes_in)) if kg and q and area]
    if not any(q > 1 for _kg, q, _a, _t in rows):
        return
    of_one, of_all = (all(_ordinary_weight(kg / (q if shared else 1), area, thin) for kg, q, area, thin in rows) for shared in (False, True))
    kg, q, area, _thin = next(x for x in rows if x[1] > 1)
    figures = (_plain(round(kg / area)), _plain(round(kg / q / area)))
    if of_one and not of_all:
        found.pop("total_weight_kg")
        found["weight_kg"] = [(order, h)]
        for item in out.said:
            if item["code"] == "weight_column_used" and item["used"] == h:
                item["why"] = ("", "")          # said before the figures were looked at: "the weight of the whole row"
        out.say("total_weight_of_one", h, [], (*figures,), check=True)
    elif of_all and not of_one:
        out.say("total_weight_of_row", h, [], (*figures,), check=True)
    else:
        out.open_total = h


def _settle_columns(headers: Sequence[Any], rows: Sequence[Dict[str, Any]], hidden: Iterable[str] = (), packed: Tuple[str, str] = ("", "")) -> _Columns:
    """build_column_map, then a look at the cells where the headers alone leave more than one reading. ``hidden``: columns
    that the sheet hides; one of them does not go before a visible column for the same field. ``packed``: (unit column, its
    word) when it says that the quantities are crates or cartons."""
    out, texts = _Columns(), [str(h or "").strip() for h in headers]
    # "No. of crates" as the only number in a list of panels says nothing about the panels
    out.packs = bool(packed[0]) or _counts_packs(texts) and not _speaks_of_panels(texts, rows) or _lists_packages(texts, rows)
    found, unseen = _candidates(texts, out.packs), set(hidden)
    if unseen:
        found = {std: sorted(items, key=lambda item: item[1] in unseen) for std, items in found.items()}
    cargo = _cargo_rows(rows, _assemble({std: items[0] for std, items in found.items()}))
    _settle_name(found, cargo)
    _settle_mark(found, texts, cargo, out)
    _settle_quantity(found, texts, cargo, out, packed)
    cargo = _with_product(cargo, out.product)
    _settle_floors(found, texts, cargo, out)
    _settle_weight(found, texts, cargo, out)
    _settle_sizes(found, texts, cargo, out)
    _settle_total_of_one(found, cargo, out)
    out.colmap = _assemble({std: items[0] for std, items in found.items() if items})
    if out.sizes_in is None and "__dims__" in out.colmap.values():
        out.sizes_in = next(h for h, std in out.colmap.items() if std == "__dims__")
    # the same header over two columns: the first one is read, and the other one was only listed among the unread ones
    for h, std in out.colmap.items():
        if std not in ("quantity", *_SIZE_KEYS, "weight_kg", "total_weight_kg", "__dims__") and not std.startswith(PAIR_PREFIX):
            continue
        again = [x for x in texts if x.startswith(h + " (column ") and x not in out.colmap and any(_written(r.get(x)) and _cell_string(r.get(x)) != _cell_string(r.get(h)) for r in cargo)]
        larger = next((x for x in again if std in _SIZE_KEYS and all(a is not None and b is not None and b >= a for a, b in zip(_millimetres(cargo, h), _millimetres(cargo, x)))), None)
        if larger:                  # the glass is never larger than its panel, so the first one may be the glass
            word = _SIZE_WORD_OF[(_field_of(h) or (std,))[0]]
            out.ask("several_size_columns", [h, larger], word=word, differ=True)
        elif again:
            out.say("header_twice", h, again, (_column_letter(texts.index(h)), ""))
    return out


# ---- a unit in a column of its own -----------------------------------------------------------------------------------
_UNIT_COLUMN_RE = re.compile(r"(?:(?:qty|quantity|weight|wt|sizes?|dims?)\.?\s*)?(?:units?|uoms?|u\s*/\s*m|units?\s+of\s+(?:measure(?:ment)?|qty|quantity))\.?|"
                             r"(?:计量|数量|重量|尺寸|计数)?单位")
_ONE_PIECE_UNIT_RE = re.compile(rf"(?:{_ONE_PIECE_WORDS})(?:\(e?s\))?", re.I)
_PACK_UNIT_RE = re.compile(r"crates?|cartons?|ctns?|cases?|box(?:es)?|packages?|pkgs?|pallets?|plts?|bundles?|bdls?|stillages?|racks?|箱|托|托盘|包|捆|架|柜|车")
_OTHER_UNIT_RE = re.compile(r"pairs?|prs?|doz(?:ens?)?|lots?|ls|sums?|rolls?|bags?|lm|rm|m2|sqm|sq\.?\s*(?:m|ft)|sqft|m3|cbm|cu\.?\s*m|对|双|副|打|卷|批|项|延米|平米|平方|平方米|"
                            r"立方|立方米|方")


def _unit_kind(v: Any) -> str:
    """What a unit counts or measures: "piece" (pcs, 块), "pack" (crate, 箱), "weight", "length", "other" (pair, m2), "" for no unit."""
    word = _bare_unit(v) if v is not None and len(str(v)) <= 40 else ""
    if word in _CELL_KG or word in _CELL_MM:
        return "weight" if word in _CELL_KG else "length"
    return next((kind for kind, rx in (("piece", _ONE_PIECE_UNIT_RE), ("pack", _PACK_UNIT_RE), ("other", _OTHER_UNIT_RE)) if rx.fullmatch(word)), "")


def _spread_units(headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> Tuple[Sequence[Dict[str, Any]], Tuple[str, str], List[Dict[str, Any]], List[str]]:
    """A unit that stands in a column of its own ("Qty 2 | Unit pair", 数量 24 | 单位 ㎡, "Weight 0.45 | UOM t") is written behind
    the figure it belongs to, so that all that holds for "2 pairs" and "0.45 t" in one cell holds here: 24 m2 were read as 24
    panels. (rows, (unit column, word) when the quantities are packages, questions, the unit columns that were read). A
    quantity with no unit for pieces in any row is one question about the column."""
    columns = [(j, h) for j, h in enumerate(headers) if h and _UNIT_COLUMN_RE.fullmatch(_plain_header(re.sub(r" \(column [A-Z]{1,3}\)$", "", h)))]
    colmap = build_column_map(headers) if columns else {}
    asked: List[Dict[str, Any]] = []
    packed, read = ("", ""), []
    for j, h in columns:
        cells = [r[h] for r in rows if r and _written(r.get(h)) and not _UNIT_COLUMN_RE.fullmatch(_plain_header(r[h]))]      # not the header again
        kinds = [_unit_kind(c) for c in cells]
        if not cells or sum(1 for k in kinds if k) < 0.8 * len(cells):
            continue                    # "Unit" over U-01, U-02: the marks
        beside = next((colmap[headers[k]] for k in (j - 1, j + 1) if 0 <= k < len(headers) and headers[k] in colmap
                       and (colmap[headers[k]] == "quantity" or _is_measure(colmap[headers[k]]))), "")
        sizes = [x for x, std in colmap.items() if std not in ("quantity", "weight_kg", "total_weight_kg") and _is_measure(std) and _header_length_unit(x) is None]
        weights = [x for x, std in colmap.items() if std in ("weight_kg", "total_weight_kg") and (std == beside or _header_weight_unit(x) is None)]
        if {*kinds} - {""} == {"length"} and (sizes or beside != "quantity"):
            owners = sizes
        elif {*kinds} - {""} == {"weight"} and (weights or beside != "quantity"):
            owners = [x for x in weights if colmap[x] == beside] or weights
        else:
            owners = [x for x, std in colmap.items() if std == "quantity"]
            counted = [(r[h], _unit_kind(r[h])) for r in rows if r and owners and _written(r.get(owners[0])) and _written(r.get(h)) and _unit_kind(r[h])]
            words = list(dict.fromkeys(_cell_string(c) for c, k in counted if k != "piece"))
            read += [h] if counted else []
            if not words:
                continue
            if all(k == "pack" for _c, k in counted) and not _speaks_of_panels(headers, rows):
                packed = (h, words[0])
                continue
            if all(k != "piece" for _c, k in counted):
                en, zh = _and_list(words[:3]), _and_list(words[:3], True)
                asked.append(_list_problem(
                    "quantity", "quantity_column_unclear", f"The figures in the column {_cell_words(owners[0])} are not numbers of panels: the column {_cell_words(h)} gives "
                    f"{en} as their unit. Write the number of panels in each row, with 'pcs' as the unit.",
                    f"{_cell_words(owners[0])} 一列不是板块的件数：{_cell_words(h)} 一列写的单位是 {zh}。请写每行的板块件数，单位写“件”。", owners[0]))
                continue
        if owners:
            read += [h] if h not in read else []
            rows = [{**r, **{x: f"{r[x]} {_cell_string(r[h])}" for x in owners if _written(r.get(x)) and (
                _is_number_cell(r[x]) or _joined_sizes(r[x]) > 1 and not _CELL_UNIT_RE.search(str(r[x])))}}
                    if r and _unit_kind(r.get(h)) not in ("", "piece") else r for r in rows]
    return rows, packed, asked, read


def _and_list(columns: Sequence[str], zh: bool = False) -> str:
    named = [_cell_words(h) for h in columns]
    if zh:
        return "、".join(named)
    return " and ".join([", ".join(named[:-1]), named[-1]] if len(named) > 1 else named)


# ---- units and totals written outside the table ----------------------------------------------------------------------
_STATED_WHAT_RE = re.compile(r"units?|dimensions?|sizes?|lengths?|measurements?|weights?|mass(?:es)?|尺寸|长度|单位|重量|单重")
_STATED_TOKEN_RE = re.compile(r"[a-z]+|\d+|毫米|厘米|英寸|英尺|公斤|千克|吨|磅|米|单位|尺寸|长度|重量|单重|均|为|用|按|以|[^\s]")
_STATED_LENGTH = {"mm": 1.0, "millimetres": 1.0, "millimeters": 1.0, "毫米": 1.0, "cm": 10.0, "centimetres": 10.0, "centimeters": 10.0, "厘米": 10.0, "m": 1000.0,
                  "metres": 1000.0, "meters": 1000.0, "米": 1000.0, "inches": 25.4, "inch": 25.4, "英寸": 25.4, "feet": 304.8, "ft": 304.8, "英尺": 304.8}
_STATED_WEIGHT = {"kg": 1.0, "kgs": 1.0, "kilograms": 1.0, "公斤": 1.0, "千克": 1.0, "t": 1000.0, "tonnes": 1000.0, "tons": 1000.0, "mt": 1000.0, "吨": 1000.0,
                  "lb": _LB, "lbs": _LB, "pounds": _LB, "磅": _LB}
_STATED_BY = {"in", ":", "=", "单位", "为", "用", "按", "以"}
_STATED_FILL = {"are", "is", "all", "given", "shown", "measured", "expressed", "and", "&", "/", ",", "、", "(", ")", "均", "the", "of", "panel", "panels", "unit", "units"}


def _stated_units(lines: Sequence[Tuple[Optional[int], str]]) -> Dict[str, Tuple[float, Optional[int], str]]:
    """Units that a title or a note gives for the whole table: "all dimensions in mm", "weights in lb, sizes in mm",
    "单位：mm、kg" -> {"to_mm": (factor, row, the words)}. Two different ones for the same thing say nothing."""
    found: Dict[str, Dict[float, Tuple[Optional[int], str]]] = {"to_mm": {}, "to_kg": {}}
    for row, line in lines:
        low = _plain_header(line)
        for m in _STATED_WHAT_RE.finditer(low):
            what = m.group(0)
            weighs, any_unit = bool(re.match(r"weight|mass|重|单重", what)), bool(re.match(r"unit|单位", what))
            stated = False
            for token in _STATED_TOKEN_RE.finditer(low, m.end()):
                word = token.group(0)
                if word == "in" and stated and re.match(r"\s*(?:$|[,;/&)、，]|and\b)", low[token.end():]):
                    word = "inches"
                if word in _STATED_BY:
                    stated = True
                elif stated and (word in _STATED_LENGTH or word in _STATED_WEIGHT):
                    key, table = ("to_kg", _STATED_WEIGHT) if word in _STATED_WEIGHT else ("to_mm", _STATED_LENGTH)
                    if any_unit or weighs == (key == "to_kg"):
                        found[key].setdefault(table[word], (row, low[m.start():token.end()]))
                        if not any_unit:
                            break
                elif word not in _STATED_FILL and not _STATED_WHAT_RE.fullmatch(word):
                    break
    return {key: (factor, *place) for key, table in found.items() if len(table) == 1 for factor, place in table.items()}


_STATED_KG_RE = re.compile(r"([\d][\d.,]*)\s*(kgs?|t|tonnes?|tons?|mt|lbs?|公斤|千克|吨)(?![a-z])")
_STATED_PIECES_RE = re.compile(r"(\d[\d,]*)\s*(?:pcs|pieces?|nos|panels?|units?|sets?|ea|件|块|樘|片|套|个)(?![a-z])")


def _stated_total(text: Any) -> Tuple[Optional[int], Optional[float]]:
    """(pieces, kg) that a line of text gives as a total: "Total: 12 pcs / 4,920 kg", "合计：12块", "Total Weight (kg): 4920"."""
    low = _plain_header(text)
    if not re.search(r"total|合计|总|共计", low):
        return None, None
    pieces, kg = _STATED_PIECES_RE.search(low), _STATED_KG_RE.search(low)
    count = int(pieces.group(1).replace(",", "")) if pieces else None
    if count is None:
        m = re.search(r"(?:qty|quantity|pcs|pieces|panels|nos|数量|件数|块数)[^\d:]*:\s*(\d[\d,]*)(?![\d.]*\s*(?:kg|t|mm|吨))", low)
        m = m or re.fullmatch(r"(?:grand\s*)?totals?\s*[:=]?\s*(\d[\d,]*)|(?:合计|总计|共计)\s*[:=]?\s*(\d[\d,]*)", low)
        count = int(next(g for g in m.groups() if g).replace(",", "")) if m else None
    mass = _measure(f"{kg.group(1)} {kg.group(2)}", _CELL_KG) if kg else None
    if mass is None:
        m = re.search(r"(?:weight|wt|mass|重量?)\s*(?:\((kg|t|lb|lbs|吨)\))?\s*[:=]\s*(\d[\d.,]*)", low)
        mass = _measure(f"{m.group(2)} {m.group(1) or 'kg'}", _CELL_KG) if m else None
    return count, mass[1] * (mass[2] or 1.0) if mass and mass[0] == "ok" else None


def _sizes_of(v: Any, n: int) -> Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]:
    """(the n numbers of a combined size cell, the factor of each unit when the cell names units). (None, None) when it
    is no such cell, or names a unit for some of the sizes only ("4.2m x 1.5m x 250")."""
    if len(str(v)) > _LONG_TEXT:
        return None, None
    v, _signs = _lettered_sizes(v)
    read = _cell_sizes(v, n)
    if read:
        return read
    if v is None or isinstance(v, (int, float)):
        return None, None
    found = _CELL_UNIT_RE.findall(str(v))
    if len(found) > 1 or (found and not re.search(r"\d\s*" + _CELL_UNIT + r"\W*$", str(v), re.I)):
        if len({_UNIT_TO_MM[u.lower()] for u in found}) > 1 or len(found) < n:
            return None, None
    return (_parse_dim_triple(v) if n == 3 else _parse_dim_pair(v)), None


#: goods that stand the way they are listed: a crate of 1,200 x 800 x 1,450 is not laid on its side. What is higher than a
#: container door ("Box section 200 x 100 x 6000") lies all the same
MAX_STANDING_MM = 2500.0
_WAY_UP_RE = re.compile(r"(?<![a-z])(?:crates?|cartons?|cases?|box(?:es)?|pallets?|drums?|bags?|cages?|cabinets?|tanks?)(?![a-z])|箱|托盘|吨袋|集装袋|桶|设备", re.I)
_PANEL_NAME_RE = re.compile(r"(?<![a-z])(?:panels?|glass|glazing|glazed|unitised|unitized|curtain\s+wall|spandrels?|shadow\s+box)(?![a-z])|板块|单元|面板|玻璃|幕墙", re.I)


def _oriented(sizes: Sequence[float], signs: Sequence[str], upright: bool) -> Tuple[float, float, float]:
    """Three sizes of a piece as (length, width, height). ``signs``: what they are in the order given ("w", "h", "t"), or
    nothing when the list does not say. The longest side is the length and the others follow in the order written, so a
    panel is the same whether its sizes stand in one cell or in three columns (a 900 x 3600 x 900 corner panel took 12
    containers one way and 9 the other). Goods with a way up (``upright``) keep it."""
    given = dict(zip(signs, sizes))
    upright = upright and (given["h"] if "h" in given else list(sizes)[2]) <= MAX_STANDING_MM
    if "l" in given:
        flat = [given["l"], *(given[s] for s in ("w", "h", "t") if s in given)]
    elif given:
        flat = [given["w"], given["h"], given["t"]]
        if upright:
            return max(given["w"], given["t"]), min(given["w"], given["t"]), given["h"]
    else:
        flat = list(sizes)
    if upright:
        return flat[0], flat[1], flat[2]
    longest = flat.pop(flat.index(max(flat)))
    return longest, flat[0], flat[1]


def _weight_problem(problem: Any, i: int, who: str, unread: Dict[str, Tuple[str, Any]], has_column: bool) -> None:
    state, cell = unread.get("weight", ("missing", None))
    if state == "bare":
        cell, other = cell
        problem(i, who, "weight", cell, "weight_unit",
                f": the weight {_cell_words(cell)} names no unit, and other weights of the column do ({_cell_words(other)}). Write the unit, for example '{_cell_string(cell)} kg'.",
                f"：重量 {_cell_words(cell)} 没有写单位，而同一列别的格写了（{_cell_words(other)}）。请写上单位，例如“{_cell_string(cell)} kg”。")
    elif state == "unit":
        problem(i, who, "weight", cell, "weight_unit",
                f": the weight {_cell_words(cell)} is not a weight of one piece in kg, t or lb. Write the weight of one panel, for example '450 kg'.",
                f"：重量 {_cell_words(cell)} 不是以 kg、t 或 lb 表示的单件重量。请写一块板的重量，例如“450 kg”。")
    elif state == "unreadable":
        problem(i, who, "weight", cell, "weight_unreadable",
                f": the weight {_cell_words(cell)} is not a number. Write the weight of one panel in kg.",
                f"：重量 {_cell_words(cell)} 不是一个数字。请写一块板的重量（kg）。")
    elif has_column:            # without a weight column one sentence about the column says it for all rows
        problem(i, who, "weight", None, "missing_weight",
                " has no usable weight: give a gross weight above 0 (kg or t), or delete the row if it is not shipped.",
                "没有可用的重量。请补一个大于 0 的毛重（kg 或 t）；不发货就删掉这一行。")


def _size_problem(problem: Any, i: int, who: str, sizes: Dict[str, float], unread: Dict[str, Tuple[str, Any]],
                  sizes_in: Optional[str], std_to_raw: Dict[str, str], row: Dict[str, Any]) -> None:
    """Names the column and the cell of a size that is missing, in the words of the sheet."""
    if "size" in unread:
        cell = unread["size"][1]
        if _joined_sizes(cell) == 2 and sizes_in:
            problem(i, who, "size", cell, "size_unreadable",
                    f": {_cell_words(cell)} gives two sizes, and the third one is missing. Write all three in mm, for example '1500 x 3600 x 180'.",
                    f"：{_cell_words(cell)} 只有两个尺寸，缺第三个。请用 mm 写全三个，例如“1500×3600×180”。")
            return
        problem(i, who, "size", cell, "size_unreadable",
                f": the size {_cell_words(cell)} is not read. Write all sizes in mm, for example '4200 x 1500 x 250'.",
                f"：尺寸 {_cell_words(cell)} 读不出来。请都用 mm 写，例如“4200 x 1500 x 250”。")
        return
    combined = next((h for h in (sizes_in, *(h for std, h in std_to_raw.items() if std.startswith(PAIR_PREFIX))) if h and not _written(row.get(h))), None)
    empty = [key for key in _SIZE_KEYS if sizes[key] <= 0]
    bad = [key for key in empty if key in unread]
    for key in bad:
        state, cell = unread[key]
        column, cell_text = _cell_words(std_to_raw[key]), _cell_words(cell)
        problem(i, who, key, cell, "size_unit" if state == "unit" else "size_unreadable",
                f": {cell_text} in the column {column} is not one length. Write the size in mm.",
                f"：{column} 一列写的是 {cell_text}，不是一个长度。请用 mm 写。")
    blank = [key for key in empty if key not in bad and key in std_to_raw]
    if blank:
        columns = ", ".join(_cell_words(std_to_raw[key]) for key in blank)
        problem(i, who, blank[0], None, "missing_size", f" has no value under {columns}. Write the size in mm, or delete the row if it is not shipped.",
                f"的 {columns} 是空的。请用 mm 写上尺寸；不发货就删掉这一行。")
    elif combined and not bad:
        problem(i, who, "size", None, "missing_size", f" has no value under {_cell_words(combined)}. Write the sizes in mm, for example '4200 x 1500 x 250'.",
                f"的 {_cell_words(combined)} 是空的。请用 mm 写上尺寸，例如“4200 x 1500 x 250”。")


# ---- rows that a person would not count ------------------------------------------------------------------------------
#: what may follow such a word when it is about the whole row: nothing, a date, a reason; "Omit bracket", "Installed at level 5",
#: "Delivered with brackets loose" say something else
_AFTER_STATE = (r"(?=\s*(?:$|[\d(:,;.\-–/]|(?:in|from|per|by|as|since|until|till|pending|due|see|rev|already|earlier|previously|"
                r"to\s+site\s*$|on\s+(?:\d|site)|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?![a-z])))")
_NOT_SHIPPED_WHOLE_RE = re.compile(
    r"(?:status|remarks?|备注|状态)?\s*[:：]?\s*(?:rev(?:ision)?\.?\s*\w{1,2}\s*[:\-–]\s*)?(?:(?:this\s+)?(?:panel|item|unit|type|row)s?\s+(?:is\s+|are\s+|has\s+been\s+)?)?(?:"
    r"(?:void(?:ed)?|delete[d]?|omit(?:ted)?|on\s+hold|hold|withdrawn|obsolete|scrapped|rejected|cancel(?:l?ed)?|"
    r"not\s+(?:used|required|reqd|needed|applicable|in\s+(?:this\s+(?:shipment|delivery|batch)|scope))|"
    r"(?:already\s+)?(?:delivered|shipped|dispatched|despatched|sent|installed))" + _AFTER_STATE +
    r"|not\s+to\s+be\s+(?:shipped|packed|delivered|loaded)(?![a-z])|do\s+not\s+(?:ship|pack|deliver|load)(?![a-z])"
    r"|(?:by\s+others|n\.?\s?i\.?\s?c\.?|甲供)\s*\.?\s*$|已(?:发货?|送货?|到货|交货?|安装|装[柜车]|出货)|(?:暂停|暂缓|不发|不装|不用|停用|报废|删除)(?=\s*(?:$|[，,。;；(（:：\d])|发货|安装))")
#: these say it wherever they stand in the remark
_CANCELLED_RE = re.compile(r"(?<![a-z])(?:cancell?ed|superseded|voided)(?![a-z])|\(\s*(?:void|cancel|deleted?)\s*\)|作废|取消(?=\s*(?:$|[，,。;；)）(（\d]))")
_NOT_SAID_OF_IT_RE = re.compile(r"(?<![a-z])(?:not|never|un|if|when|once|until|unless|before|replac\w*|supersedes|instead|previous|old)(?![a-z])[^.;]{0,30}$|代替|替代|替换|未$|不$|原$")


def _not_shipped(v: Any, own: bool = False) -> bool:
    """Whether a remark says that the row is not packed: CANCELLED, VOID, "Omitted in Rev C", ON HOLD, "Delivered 12 Nov",
    已发货. "To be delivered", "Glass by others" and "Replaces cancelled CW-03" do not. ``own``: the cell is the mark or the
    name, in which only the plain words count."""
    if not isinstance(v, str) or len(v) > _LONG_TEXT:
        return False
    low = _label_text(v).lower()
    if not own and _NOT_SHIPPED_WHOLE_RE.match(low):
        return True
    return any(not _NOT_SAID_OF_IT_RE.search(low[:m.start()]) for m in _CANCELLED_RE.finditer(low))


_ITEM_HEADER_RE = re.compile(r"(?:item|s/?n|serial|line|pos(?:ition)?|ref|no|nr|wbs)\.?\s*(?:no|nr|number)?s?\.?|#|序号|编号|项次|项目|行号|column [A-Z]{1,2}, no header")


def _parts_under_panels(headers: Sequence[str], cargo: Sequence[Dict[str, Any]], out: Sequence[Dict[str, Any]], kept: Sequence[_Kept], colmap: Dict[str, str],
                        row_of: Any) -> Optional[Dict[str, Any]]:
    """1 Panel CW-01, 1.1 Vision glass, 1.2 Spandrel glass, each with its own weight: the glass is in the panel, and counted
    again it made 24 pieces and 6,044 kg of 8 panels and 3,300 kg."""
    for h in headers:
        if not h or not (_ITEM_HEADER_RE.fullmatch(_plain_header(h)) or _ITEM_HEADER_RE.fullmatch(h)) or colmap.get(h) not in (None, "id", "name", "part_no"):
            continue
        numbers = [re.sub(r"\.0$", "", _cell_string(r.get(h))).rstrip(".") if _written(r.get(h)) else "" for r in cargo]
        place = {x: n for n, x in reversed(list(enumerate(numbers))) if re.fullmatch(r"\d+(?:\.\d+)*", x)}
        under = [(n, place[x.rpartition(".")[0]]) for n, x in enumerate(numbers) if re.fullmatch(r"\d+(?:\.\d+)+", x) and x.rpartition(".")[0] in place]
        if not under:
            continue
        n, over = under[0]
        (where, where_zh), (first, first_zh) = (_label(row_of(kept[k].at), numbers[k]) for k in (n, over))
        named = "; ".join(f"{numbers[k]} {_cell_words(out[k]['name'])}: {out[k]['quantity']:,} x {_plain(float(out[k]['weight_kg']))} kg"
                          for k, _o in under[:3]) + (" ..." if len(under) > 3 else "")
        rows, rows_zh = _rows_text([row_of(kept[k].at) for k, _o in under])
        return {**_list_problem(
            "mark", "parts_under_panel", f"{where} is listed under {first[:1].lower() + first[1:]}. Are these rows parts of the panel over them ({named})? If they are, "
            f"their weight is in the {_plain(float(out[over]['weight_kg']))} kg of the panel, and they would be packed twice: delete {rows}. If they are goods of their own, "
            f"give them whole numbers under {_cell_words(h)}.",
            f"{where_zh}列在{first_zh}下面。这些行是不是上面那块板的零件（{named}）？如果是，它们的重量已经在那块板的 {_plain(float(out[over]['weight_kg']))} kg 里，"
            f"会重复装一次：请删掉{rows_zh}。如果是单独的货，请在 {_cell_words(h)} 一列给它们写整数编号。", len(under)), "row": row_of(kept[n].at)}
    return None


def _judge_dropped_rows(rows: Sequence[Dict[str, Any]], dropped: Sequence[Tuple[int, str, str]], std_to_raw: Dict[str, str], sizes_in: Optional[str],
                        out: Sequence[Dict[str, Any]], number_of: Any, problem: Any, factor_of: Dict[str, float]) -> List[Dict[str, Any]]:
    """Every row the reader left out, with the reason. A row that names a piece or holds a quantity, a weight or a size
    is cargo whose figures are missing: a problem that stops the plan. A heading, a note, a repeated header and a row
    with quantity 0 are only listed. ``factor_of``: how each figure column was read (to mm or kg)."""
    marks = [str(v) for m in out for v in (m.get("id"), m.get("name")) if v and not re.fullmatch(r"row \d+", str(v))]
    shapes, kept_headings = {_mark_shape(v) for v in marks}, any(_HEADING_RE.match(v.strip()) for v in marks)
    # the column that counts the rows: a word in it, where 1, 2, 3 should stand, says that the row is no line of the list
    numbered = [h for h in next((r for r in rows if r), {}) if h and (h not in std_to_raw.values() or h == std_to_raw.get("id"))
                and (_norm_header(h) in _SERIAL_KEYS or _norm_header(h).rstrip(".:") in ("s/n", "sn", "item", "s/no"))]
    numbered = [h for h in numbered if 2 * sum(1 for r in rows if r and re.fullmatch(r"\d+(?:\.\d+)*", _cell_string(r.get(h)))) >= sum(1 for r in rows if r and _written(r.get(h)))]
    in_notes, last = False, 0       # below "Notes:", "Legend" or a table of revisions, until the next row with figures
    size_columns = [h for std, h in std_to_raw.items() if std in _SIZE_KEYS or std == "__dims__" or std.startswith(PAIR_PREFIX)]
    if sizes_in and sizes_in not in std_to_raw.values():
        size_columns.append(sizes_in)
    weight_columns = [std_to_raw[k] for k in ("weight_kg", "total_weight_kg") if k in std_to_raw]
    figure_columns = [std_to_raw[k] for k in ("quantity",) if k in std_to_raw] + weight_columns + size_columns
    named = any(k in std_to_raw for k in ("name", "id", "part_no", "category", "spec"))
    not_used: List[Dict[str, Any]] = []

    def number(h: str) -> bool:
        """The cell holds a usable figure of its column; "26/9" beside "Date" at the foot of the list does not."""
        v = r.get(h)
        if h == std_to_raw.get("quantity"):
            return _quantity_cell(v)[0] == "ok"
        table = _CELL_KG if h in weight_columns else _CELL_MM
        state, value, _factor = _measure(v, table)
        return (state in ("ok", "unit") and value != 0) or bool(h in size_columns and (_sizes_of(v, 3)[0] or _sizes_of(v, 2)[0]))

    for i, why, label in _checked(dropped):
        r, row_no = rows[i - 1], number_of(i)
        in_notes, last = in_notes and i == last + 1, i          # a panel or a total stood between
        cells = {h: v for h, v in r.items() if isinstance(h, str) and _written(v)}
        if not cells:
            continue
        # named by the mark, as every other question; a row without one by its name
        label = next((str(r.get(std_to_raw[k])).strip() for k in ("id", "part_no") if k in std_to_raw and _written(r.get(std_to_raw[k]))
                      and _norm_header(std_to_raw[k]) not in _SERIAL_KEYS), label)

        def leave(mark: str, en: str, zh: str, kind: str = "other") -> None:
            """``kind``: "other" where goods may be missing from the count, and nothing else does."""
            not_used.append({"row": row_no, "mark": mark, "why": en, "why_zh": zh, "kind": kind})

        if why == "header_again" or sum(1 for h, v in cells.items() if h in std_to_raw.values() and _norm_header(v) == _norm_header(h)) >= 2:
            leave("", "the header again", "重复的表头", "heading")
            continue
        units = {h: _CELL_KG.get(u) if h in weight_columns else _CELL_MM.get(u) for h, u in (
            (h, _bare_unit(cells[h])) for h in weight_columns + size_columns if h in cells)}
        other = [h for h, factor in units.items() if factor and factor != factor_of.get(h, factor)]
        if why != "zero_quantity" and other:
            # "cm, cm, cm, t" further down than under the header: the sizes under it were read in another unit
            listed, unit = ", ".join(_cell_words(cells[h]) for h in units), _bare_unit(cells[other[0]])
            bare = re.sub(r"\s*[(\[（][^)\]）]*[)\]）]\s*$", "", other[0])
            problem(i, "", "unit", listed, "row_of_units", f" gives units ({listed}) that the columns were not read in. Write the unit in the header, for example "
                    f"'{bare} ({unit})', and delete this row.",
                    f"写的是单位（{listed}），和各列读取时用的单位不同。请把单位写进表头，例如“{bare}({unit})”，并删掉这一行。")
            leave("", "a row of units", "单位行", "heading")
            continue
        if why == "zero_quantity":
            leave(label, "the quantity is 0", "数量是 0", "zero")
            continue
        filled = [h for h in figure_columns if number(h)]
        said = [h for h in figure_columns if _written(r.get(h)) and _cell_string(r.get(h)) not in ("0", "0.0")]
        lone = str(next(iter(cells.values()))).strip() if len(cells) == 1 else ""
        texts = [str(v).strip() for v in cells.values() if isinstance(v, str)]
        mark = label or (lone if not filled else "")
        footer = _footer_kind(cells) if not filled else ""
        in_notes = not filled and (in_notes or footer == "note" or bool(re.match(r"legend|abbreviations?|revisions?|图例", _first_words(cells), re.I)))
        # the serial number of a panel is no word: 司机 | 赵六 and "Seal No. | SG123456" are no lines of the list
        no_line = any(isinstance(cells.get(h), str) and re.search(r"[^\W\d_]{2}", cells[h]) and not re.search(r"\d", cells[h]) for h in numbered) and not (
            label and _mark_shape(label) in shapes and re.search(r"\d", label))
        if footer or not filled and (no_line or not any(re.search(r"\w", str(v)) for v in cells.values())):
            kind = footer or ("note" if no_line else "heading")
            why_en, why_zh = {"signature": ("a line with names or dates, no panel", "签字、日期等，不是板块"),
                              "note": ("read as a note: no quantity, weight or size in the row", "按备注处理：这一行没有数量、重量和尺寸")}.get(
                                  kind, ("a line without words or figures", "没有文字和数字的一行"))
            leave(_cell_words(texts[0], 60).strip("'") if texts else "", why_en, why_zh, kind)
            continue
        if not named:
            continue            # one sentence about the missing mark column says it for all rows
        if why in ("no_name", "note") and filled:
            problem(i, "", "mark", label or None, "missing_mark", " has figures but no panel mark or name. Write the mark, or delete the row if it is not a panel.",
                    "有数字，但没有板块编号或名称。请写上编号；如果不是板块，请删掉这一行。")
            leave(mark, "no panel mark or name", "没有板块编号或名称")
            continue
        open_figure = any(re.fullmatch(r"tb[acd]|to be .{1,20}|later|\?+|待定|待确认|待补|暂无|未定", _cell_string(r.get(h)))
                          for h in weight_columns + size_columns)
        piece = bool(label) and why != "note" and (filled or open_figure or _looks_like_a_mark(label, shapes, kept_headings) or any(
            _looks_like_a_mark(str(r.get(std_to_raw[k]) or ""), shapes, kept_headings) for k in ("id", "part_no") if k in std_to_raw))
        if piece:
            if not (weight_columns or size_columns):
                leave(mark, "no weight and no size", "没有重量和尺寸")
                continue        # the missing columns are named once
            words = sorted({str(r.get(h)).strip() for h in said if h in weight_columns + size_columns})
            en = f" (the cells say {', '.join(_cell_words(w) for w in words[:3])})" if words else ""
            zh = f"（格子里写的是 {'、'.join(_cell_words(w) for w in words[:3])}）" if words else ""
            problem(i, label, "weight", ", ".join(words[:3]) or None, "no_weight_no_size",
                    f" has no weight and no size{en}. Write them, or delete the row if it is not shipped.",
                    f"没有重量，也没有尺寸{zh}。请补上；不发货就删掉这一行。")
            leave(mark, "no weight and no size", "没有重量和尺寸")
            continue
        # one text alone is a heading or a note; more cells than that, and nobody knows what they are, may be goods
        line = mark or texts[0] if texts else ""
        # "1 | All dimensions in mm", "a) | Glass by others": numbered notes, when the numbers of the list have gone further already
        point = re.fullmatch(r"\(?(\d{1,2}|[a-z])[).]?", _cell_string(next(iter(cells.values()))))
        if point and len(cells) == 2 and texts and re.search(r"[^\W\d_]\s+[^\W\d_]", texts[-1]) and (
                not point.group(1).isdigit() or any(_cell_string(r_.get(next(iter(cells)))) == point.group(1) for r_ in rows[:i - 1] if r_) or not numbered and "9" not in shapes):
            in_notes = True
        kind = "note" if in_notes or len(line) > 60 or re.search(r"[.;。；]\s*$", line) else "heading" if len(cells) == 1 or _HEADING_RE.match(_label_text(line)) else "other"
        leave(_cell_words(line, 60).strip("'"), "read as a heading or a note: no quantity, weight or size in the row", "按标题或备注处理：这一行没有数量、重量和尺寸", kind)
    return not_used


_ONLY_TOTAL_RE = re.compile(r"(?:grand\s*|sub[\s\-]*)?totals?\s*[:.]?|(?:本页|本层|本批|本区|总)?(?:合计|小计|总计|汇总|累计|共计)\s*[:.]?", re.I)


def _sum_rows(rows: Sequence[Dict[str, Any]], std_to_raw: Dict[str, str], size_columns: Sequence[str], kg_of: Any) -> Dict[int, str]:
    """{input position: label} of the rows that only add up others. A tower list has one per floor, often with no label
    ("| 10 |") or with the floor as its mark ("L5 | 10"); it was asked about as a panel without a mark. Such a row gives
    no size, and its pieces - or its mass, when it gives no pieces - are the sum of the rows since an earlier sum row, or
    of the rows under it when the floor stands above its panels. ``kg_of(row, pieces)``: the mass that a row gives."""
    marks = [std_to_raw[k] for k in ("id", "name", "part_no") if k in std_to_raw]
    found: Dict[int, str] = {}
    since: List[Tuple[int, float, int]] = [(0, 0.0, 0)]         # pieces, kg and rows of cargo before each sum row
    pieces, kg, cargo = 0, 0.0, 0
    above: List[Tuple[int, str, int, int]] = []                 # floors with a count that stand above their panels

    def look_above() -> None:
        for item in list(reversed(above)):
            at, label, count, before = item
            if count == pieces - before:
                found[at] = label
                above.remove(item)

    for i, r in enumerate(_checked(rows), 1):
        if not r:
            continue
        texts = [str(v).strip() for v in r.values() if isinstance(v, str) and _written(v) and re.search(r"[^\W\d_]", v) and not _unit_kind(v)]
        label = next((str(r.get(h)).strip() for h in marks if _written(r.get(h))), "")
        given = [h for h in size_columns if _written(r.get(h)) and re.search(r"\d", str(r.get(h)))]          # "(W x H x D)" is no size
        sized = bool(given)
        state, count = _quantity_cell(r.get(std_to_raw["quantity"])) if "quantity" in std_to_raw else ("missing", 1)
        mass = kg_of(r, 1)
        total_word = next((t for t in ([label] if label else texts) if _reads_as_total(t)), "")
        sums = [(pieces - p, kg - k) for p, k, n in reversed(since) if cargo > n]
        if total_word and len(given) == 1 and len(size_columns) > 1:
            sized = False                       # "Total gross weight | 9,900" under Depth, where there was room: no panel has one size only
        if sized and _ONLY_TOTAL_RE.fullmatch(_label_text(label)) and state == "ok" and any(count == p for p, _k in sums):
            found[i] = label                    # "TOTAL:" with every column added up, the widths as well
        elif not sized and not total_word and state == "ok" and mass is not None and cargo > 1 and any(count == p and _near(mass, k) for p, k in sums):
            found[i] = label or next(iter(texts), "(no label)")         # pieces and kg are both the sum of the rows above, whatever the label says
        elif total_word and not sized:
            found[i] = total_word
        elif sized or not (state == "ok" or mass is not None) or not all(_HEADING_RE.match(t) for t in texts) or label and not _HEADING_RE.match(label):
            if sized or label and (state == "ok" or mass is not None):
                pieces += count if state in ("ok", "missing") else 0
                kg += kg_of(r, count if state in ("ok", "missing") else 0) or 0.0
                cargo += 1
            continue
        elif any(count == p for p, _k in sums) if state == "ok" else any(_near(v, k) for v in (mass, mass * 1000.0) for _p, k in sums):
            found[i] = label or next(iter(texts), "(no label)")
        else:
            if label and state == "ok" and mass is None:
                look_above()
                above.append((i, label, count, pieces))
            continue
        look_above()
        since.append((pieces, kg, cargo))
    look_above()
    return found


def _maybe_pieces(headers: Sequence[Any], colmap: Dict[str, str], cargo: Sequence[Dict[str, Any]], totals: Sequence[Dict[str, Any]]) -> List[Tuple[str, List[int], str]]:
    """Unread columns that may hold the number of pieces, when the list has no quantity column: [(header, its numbers, the
    kind of _count_header)]. Whole numbers, with or without "pcs", that do not only count the rows; or a header that says
    which pieces it counts (per floor, of the glass). A total under the column that is its sum shows that it counts."""
    serial = {h for h, std in colmap.items() if std == "id" and _norm_header(h).rstrip(".:") in ("no", "nr", "number", "num", "数目")}
    found = []
    for h in dict.fromkeys(str(x or "").strip() for x in headers):
        if not h or h in colmap and h not in serial:
            continue
        low = _plain_header(h)
        if _IN_PAIRS_RE.search(low):
            continue
        kind = (_count_header(h) or ("level" if _LEVEL_HEADER_RE.fullmatch(low) else "", False))[0]
        cells = [r.get(h) for r in cargo if _written(r.get(h))]
        read = [_quantity_cell(c) for c in cells]
        if not cells or len(cells) < 0.5 * len(cargo) or any(state not in ("ok", "zero") for state, _n in read):
            continue
        numbers = [n for _state, n in read]
        summed = any(_quantity_cell(r.get(h)) == ("ok", sum(numbers)) for r in totals) and len(numbers) > 1
        if set(numbers) <= {1} and len(numbers) == len(cargo) and kind != "level" or not summed and not kind and (
                _is_serial(numbers) or max(numbers) > 999 or _SAYS_OTHER_RE.search(low)):
            continue
        if summed and not kind and re.search(r"(?<![a-z])(?:mm|cm|kg|m2|sqm)(?![a-z])", low):
            continue
        found.append((h, numbers, kind))
    return found


_COUNT_IN_TEXT_RE = re.compile(r"(?:^|[\s(,\[\-–])(\d{1,3})\s*(?:pcs?|nos?|pieces?|panels?|off|sets?|件|块|樘|套)(?![a-z])\.?[)\]]?\s*$|[\s(][x×*]\s?(\d{1,3})\)?\s*$|^(\d{1,3})\s?[x×*]\s*(?=[^\d\s])")


def _count_in_text(v: Any) -> int:
    """The pieces that a mark names in its text: "CW-01 (4 pcs)", "CW-01 x4", "4 x CW-01" -> 4, else 0."""
    if not isinstance(v, str) or len(v) > _LONG_TEXT or _joined_sizes(v) > 2 or re.search(r"\d{3}\s*[x×*]\s*\d+\D*$", v):
        return 0                    # "1500 x 390": sizes
    m = _COUNT_IN_TEXT_RE.search(_cell_string(v))
    return int(next(g for g in m.groups() if g)) if m else 0


#: what an unread column of whole numbers counts when it is not pieces
_SAYS_OTHER_RE = re.compile(
    r"(?<![a-z])(?:floors?|levels?|lvl|storeys?|zone|area|block|tower|phase|stage|grid|axis|lines?|s/?n|seq|sequence|sort|index|priority|rev|revision|sheet|page|dwg|drawings?|"
    r"date|year|month|week|day|code|hs|id|ref|crates?|box|carton|case|package|pkg|pallet|bundle|stillage|rack|gridlines?|elevations?|facades?|side|rows?|container|truck|trip|lot|batch|section|bay|room|items?|positions?|pos|price|cost|rate|value|usd|sgd|eur|"
    r"rmb|m2|sqm|volume|cbm|m3|layers?|type|grade|class|colou?r|ral|angle|degrees?|deg|glass|thickness|dia|diameter|radius|length|width|height|depth|weight|mass|wt|size|"
    r"mm|cm|kgs?|delivery|shipment|group|step|bolts?|screws?|brackets?|anchors?|holes?)(?![a-z])|层|区|栋|轴|序|号|日期|[年月日周]|版|图|页|价|金额|面积|体积|箱|架|车|批|"
    r"色|角|型|标高|备注|优先|顺序|[长宽高厚重]")


def _missing_columns(headers: Sequence[Any], colmap: Dict[str, str], rows: Sequence[Dict[str, Any]], name_from: Optional[str],
                     out: Sequence[Dict[str, Any]] = (), cargo: Sequence[Dict[str, Any]] = (), totals: Sequence[Dict[str, Any]] = (),
                     sizes_in: Optional[str] = None) -> List[Dict[str, Any]]:
    """What the list lacks as a whole, named once: the mark column, the weight column, a size column, or a column that
    may be the quantity. The old hint asked to rename a weight or size column when the mark was the one not found."""
    std_to_raw = {std: h for h, std in colmap.items()}
    unread = [h for h in (str(x or "").strip() for x in headers) if h and h not in colmap]
    shown = ", ".join(_cell_words(h) for h in unread[:6]) + (f" and {len(unread) - 6} more" if len(unread) > 6 else "")
    not_read = (f" Columns not read: {shown}.", f"没有读的列：{shown}。") if unread else ("", "")
    missing: List[Dict[str, Any]] = []

    def add(field: str, code: str, en: str, zh: str, value: Any = None) -> None:
        missing.append(_list_problem(field, code, en, zh, value))

    def of_a_part(fields: Sequence[str]) -> List[str]:
        return [h for h in unread if (_field_of(h) or ("",))[0] in fields and _owner(h) in ("part", "pack")]

    if not colmap:
        add("list", "no_header", "No header row was found. The list needs one row with the column names, for example: Panel Mark, Qty, "
            "Unit Wt (kg), Length (mm), Width (mm), Thickness (mm).",
            "没有找到表头。清单需要一行列名，例如：板块编号、数量、单重(kg)、长(mm)、宽(mm)、厚(mm)。")
        return missing
    if name_from is None and "name" not in std_to_raw:
        texty = max((h for h in unread if _mark_header(h) and any(_written(r.get(h)) for r in rows)), key=_mark_header, default=None) or next(
            (h for h in unread if sum(1 for r in rows if re.search(r"[^\W\d_]", str(r.get(h) or ""))) * 2 > len(rows)), None)
        en = f"Rename the column {_cell_words(texty)} to 'Panel Mark' if it holds the mark." if texty else "Rename the column that holds it to 'Panel Mark'."
        zh = f"如果 {_cell_words(texty)} 一列是编号，请把表头改成“板块编号”。" if texty else "请把那一列的表头改成“板块编号”。"
        add("mark", "missing_mark_column", "No column with the panel mark or name was found. " + en + not_read[0], "没有找到板块编号或名称列。" + zh + not_read[1])
    if "weight_kg" not in std_to_raw and "total_weight_kg" not in std_to_raw:
        per, part = next((h for h in unread if _per_size_weight(h)), None), of_a_part(("weight_kg", "total_weight_kg"))
        en = f" {_cell_words(per)} is a weight per area or length, not the weight of a panel." if per else ""
        zh = f"{_cell_words(per)} 是每平方米或每米的重量，不是一块板的重量。" if per else ""
        if part:
            en += f" {_and_list(part)} {'is' if len(part) == 1 else 'are'} the weight of a part or of the packaging, not of the panel."
            zh += f"{_and_list(part, True)} 是零件或包装的重量，不是整块板的。"
        add("weight", "missing_weight_column", "No weight column was found." + en + " Name the column with the weight of one panel 'Unit Wt (kg)'." + not_read[0],
            "没有找到重量列。" + zh + "请把单件重量那一列的表头写成“单重(kg)”。" + not_read[1])
    have = {k for k in _SIZE_KEYS if k in std_to_raw}
    for std in colmap.values():
        if std.startswith(PAIR_PREFIX):
            have.update(std[len(PAIR_PREFIX):].split(":"))
    if not sizes_in and "__dims__" not in std_to_raw and len(have) < 3 and not (out and all(min(float(m[k]) for k in _SIZE_KEYS) > 0 for m in out)):
        found = [h for h, std in colmap.items() if std in _SIZE_KEYS or std.startswith(PAIR_PREFIX)]
        names, part = _and_list(found), of_a_part(_SIZE_FIELDS)
        en = (f"The third size of the panel was not found; the list gives {names}. Name the missing column, for example 'Thickness (mm)' or 'Length (mm)'."
              if len(have) == 2 else "The sizes of the panel were not all found" + (f"; the list gives {names}" if found else "")
              + ". The list needs three columns, for example 'Length (mm)', 'Width (mm)' and 'Thickness (mm)', or one column 'Size (mm)' with "
              "1500 x 3600 x 180 in each cell.")
        zh = (f"只找到 {_and_list(found, True)}，缺第三个尺寸。请给那一列写上表头，例如“厚(mm)”或“长(mm)”。" if len(have) == 2 else
              "尺寸列不全" + (f"，只找到 {_and_list(found, True)}" if found else "") + "。需要三列，例如“长(mm)”“宽(mm)”“厚(mm)”；只用一列“尺寸(mm)”，"
              "每格写 1500×3600×180，也可以。")
        if part:
            en += f" {_and_list(part)} {'is' if len(part) == 1 else 'are'} the size of a part, an opening or the packaging, not of the whole panel."
            zh += f"{_and_list(part, True)} 是零件、洞口或包装的尺寸，不是整块板的。"
        other = [h for h in unread if h not in part and _size_words(h) == 0 and _is_measure((_field_of(h) or ("",))[0]) and not _field_of(h)[0].endswith("weight_kg")]
        if other:
            en += (f" {_and_list(other)} {'was' if len(other) == 1 else 'were'} not taken for it, because the header names something else than the panel. If it is the size of the "
                   "whole panel, rename it, for example 'Thickness (mm)'.")
            zh += f"没有用 {_and_list(other, True)}，因为表头写的不是整块板。如果它就是整块板的尺寸，请改表头，例如“厚(mm)”。"
        add("size", "missing_size_column", en + not_read[0], zh + not_read[1])
    if "quantity" not in std_to_raw and rows:
        maybe = _maybe_pieces(headers, colmap, cargo, totals)
        some = [(h, numbers) for h, numbers, kind in maybe if kind not in ("per", "part", "pack")]
        partly = [(h, numbers) for h, numbers, kind in maybe if kind in ("per", "part", "pack")]
        stated = [n for n, _kg in (_stated_total(" ".join(str(v) for v in r.values() if isinstance(v, str))) for r in totals) if n and n != len(out)]
        # "TOTAL | 12" under a column of texts: no column of numbers explains the 12
        wordy = [h for h in unread if not _SAYS_OTHER_RE.search(_plain_header(h)) and not any(_is_number_cell(r.get(h)) for r in cargo if _written(r.get(h)))]
        stated += [n for r in totals for state, n in (_quantity_cell(r.get(h)) for h in wordy + [x for x in (name_from, std_to_raw.get("name")) if x]) if state == "ok" and n != len(out)]
        one = (" If each row is one piece, add a column 'Qty' with 1 in every row.", "如果每行就是一件，请加一列“数量”，每行写 1。")
        named = {h: [n for n in (_count_in_text(r.get(h)) for r in cargo) if n] for h in dict.fromkeys(x for x in (name_from, std_to_raw.get("id"), std_to_raw.get("name"), *unread) if x)}
        within = next((h for h, ns in named.items() if len(ns) >= 0.5 * len(cargo) > 0 and max(ns) > 1), None)

        def listed(items: Sequence[Tuple[str, List[int]]], zh: bool = False) -> str:
            texts = [f"{_cell_words(h)} ({', '.join(str(n) for n in ns[:4])}{' ...' if len(ns) > 4 else ''})" for h, ns in items[:4]]
            return "、".join(texts) if zh else " or ".join([", ".join(texts[:-1]), texts[-1]] if len(texts) > 1 else texts)

        measured = [h for h in unread if re.search(r"qty|quantity|数量|工程量", _plain_header(h)) and not _count_header(h) and any(_is_number_cell(r.get(h)) for r in cargo if _written(r.get(h)))]
        if measured and not some:
            add("quantity", "quantity_column_unclear", f"{_and_list(measured)} {'is' if len(measured) == 1 else 'are'} not a number of pieces, and no other column gives one. Add a "
                "column 'Qty' with the number of panels of each row.",
                f"{_and_list(measured, True)} 不是件数，别的列也没有件数。请加一列“数量”，写每行的板块件数。", ", ".join(measured))
        elif some:
            add("quantity", "quantity_column_unclear", f"No quantity column was found. Is the column {listed(some)} the number of pieces? If it is, rename the column to 'Qty'."
                + (" If the pieces are spread over several columns, add one column 'Qty' with their sum." if len(some) > 1 else "") + one[0],
                f"没有找到数量列。{listed(some, True)} 是不是件数？是的话请把表头改成“数量”。" + ("如果件数分在几列里，请加一列“数量”写合计。" if len(some) > 1 else "") + one[1],
                ", ".join(h for h, _n in some))
        elif partly:
            add("quantity", "quantity_column_unclear", f"No column gives all pieces of a row: {listed(partly)} counts only a part of them, or something else than panels. "
                "Add a column 'Qty' with the number of panels of each row.",
                f"没有一列是整行的件数：{listed(partly, True)} 只是其中一部分，或者数的不是板块。请加一列“数量”，写每行的板块件数。", ", ".join(h for h, _n in partly))
        elif within:
            example = next(r.get(within) for r in cargo if _count_in_text(r.get(within)) > 1)
            add("quantity", "quantity_column_unclear", f"No quantity column was found, but the column {_cell_words(within)} names a number of pieces in its text, for example "
                f"{_cell_words(example)}. Write the number of pieces into a column 'Qty' of its own.",
                f"没有找到数量列，但 {_cell_words(within)} 一列的文字里写了件数，例如 {_cell_words(example)}。请另加一列“数量”，把件数写进去。", example)
        elif stated:
            add("quantity", "quantity_column_unclear", f"No quantity column was found, but the total of the list says {stated[0]:,} pieces and it has {len(out):,} rows. "
                "Add a column 'Qty' with the number of pieces of each row.",
                f"没有找到数量列，但清单合计写的是 {stated[0]:,} 件，而它只有 {len(out):,} 行。请加一列“数量”，写每行的件数。", stated[0])
    return missing


def _list_problem(field: str, code: str, en: str, zh: str, value: Any = None) -> Dict[str, Any]:
    """A question about the list as a whole, not about one row."""
    return {"row": None, "mark": "", "field": field, "value": None if value is None else str(value)[:120], "code": code, "item": None, "text": en, "text_zh": zh}


def _reading_record(headers: Sequence[Any], colmap: Dict[str, str], rows: Sequence[Dict[str, Any]], out: Sequence[Dict[str, Any]], *,
                    problems: Sequence[Dict[str, Any]], whole: Sequence[Dict[str, Any]] = (), units: Sequence[Dict[str, Any]] = (), name_from: Optional[str] = None,
                    also_read: Iterable[Optional[str]] = (),
                    summary_rows: Sequence[Dict[str, Any]] = (), rows_not_used: Sequence[Dict[str, Any]] = (),
                    kept_rows: Optional[Sequence[Optional[int]]] = None) -> Dict[str, Any]:
    """The dict of last_reading(). problems is what a person reads (_grouped); problems_by_row the same row by row,
    with "item", the position of the row in the materials (None: the row is not among them). ``also_read``: columns that
    give no field of their own but were used, a column of units or the thickness beside a column of sizes."""
    seen = {*colmap, "row_type", *also_read}
    unread = [h for h in (str(x or "").strip() for x in headers) if h and h not in seen]
    numbers = list(kept_rows or [])
    digest = {}
    for h in dict.fromkeys(unread):
        mark = next((raw for raw, std in colmap.items() if std == "id"), name_from)
        cells = sorted(f"{r.get(mark) if mark else ''}\t{str(r.get(h)).strip()}" for r in rows if r.get(h) not in (None, "") and str(r.get(h)).strip())
        digest[h] = hashlib.sha256("\n".join(cells).encode("utf-8")).hexdigest()
    return {
        "unmapped_columns": unread,
        "units": list(units),
        "name_from": name_from,
        "skipped_summary_rows": list(summary_rows),
        "rows": numbers if kept_rows is not None else None,
        "sheet": None,
        "sheets_not_read": [],
        "rows_used": len(out),
        "pieces": sum(int(m["quantity"]) for m in out),
        "total_kg": round(sum(float(m["total_weight_kg"]) for m in out), 3),
        "rows_not_used": sorted(rows_not_used, key=lambda x: x["row"] or 0),
        "assumptions": [],
        "problems": [{**p, "rows": [p["row"]] if p.get("row") else []} for p in whole] + _grouped(problems),
        "problems_by_row": [*whole, *problems],
        "unread_columns_digest": digest,
    }


def _assumption(code: str, rows: Sequence[Any], en: str, zh: str, check: bool = False) -> Dict[str, Any]:
    """Something taken for granted. "check" is there, and True, where the figures may be wrong although the list was read:
    its own total disagrees, or a column was left out that could multiply the pieces."""
    return {"code": code, "text": en, "text_zh": zh, "rows": sorted({int(n) for n in rows if n}), **({"check": True} if check else {})}


_UNIT_NAMES = {("to_mm", 1.0): "mm", ("to_mm", 10.0): "cm", ("to_mm", 1000.0): "m", ("to_mm", 25.4): "inches", ("to_mm", 304.8): "feet",
               ("to_kg", 1.0): "kg", ("to_kg", 1000.0): "t", ("to_kg", 0.001): "g", ("to_kg", 0.45359237): "lb"}


def _column_notes(settled: _Columns, cargo: Sequence[Dict[str, Any]], hidden: Sequence[str] = ()) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(what is said, what is asked) about columns that give the same thing, with the sums a person can check."""
    said: List[Dict[str, Any]] = []
    asked: List[Dict[str, Any]] = []

    def pieces(h: str) -> str:
        return f"{sum(n for state, n in (_quantity_cell(r.get(h)) for r in cargo) if state == 'ok'):,}"

    for item in settled.said:
        code, used, left, why = item["code"], item["used"], item["left"], item["why"]
        name, others = _cell_words(used), _and_list(left)
        verb = "is" if len(left) == 1 else "are"
        if code == "quantity_column_used":
            en = f"The column {name} is used as the number of pieces ({pieces(used)} in all{'; ' + why[0] if why[0] else ''})"
            zh = f"件数用的是 {name} 一列（合计 {pieces(used)} 件{'；' + why[1] if why[1] else ''}）"
            if left:
                en += "; " + _and_list_of([f"{_cell_words(h)} ({pieces(h)})" for h in left]) + f" {verb} not"
                zh += "，没有用 " + "、".join(f"{_cell_words(h)}（{pieces(h)}）" for h in left)
        elif code == "mark_column_used":
            en, zh = f"The column {name} is taken as the panel mark", f"把 {name} 一列当作板块编号"
        elif code == "quantity_is_product":
            en = f"The number of pieces is {_cell_words(left[0])} x {_cell_words(left[1])} in each row ({pieces(used)} in all)"
            zh = f"件数按每行的 {_cell_words(left[0])} × {_cell_words(left[1])} 算（合计 {pieces(used)} 件）"
        elif code == "packages_are_pieces":
            unit = (f", unit {_cell_words(why[1])}", f"，单位 {_cell_words(why[1])}") if why[0] else ("", "")
            en, zh = f"The list counts packages ({name}{unit[0]}): one package is taken as one piece", f"清单数的是箱（{name}{unit[1]}）：一箱按一件算"
            if left:
                en, zh = en + f"; {others} {verb} not used", zh + f"，没有用 {_and_list(left, True)}"
        elif code == "weight_column_used":
            of_the_row, only = why
            what = ("the weight of the whole row", "整行的重量") if only else ("the weight of one piece", "单件重量")
            en, zh = f"The column {name} is used as {what[0]}", f"{what[1]}用的是 {name} 一列"
            if of_the_row:
                en, zh = en + f", and {_cell_words(of_the_row)} as the weight of the whole row", zh + f"，{_cell_words(of_the_row)} 是整行的重量"
            if left:
                en, zh = en + f"; {others} {verb} not", zh + f"，没有用 {_and_list(left, True)}"
        elif code == "total_weight_of_one":
            en = f"The column {name} is taken as the weight of one panel, {why[0]} kg/m2; shared among the pieces of the row it would be {why[1]} kg/m2"
            zh = f"{name} 一列按一块板的重量读，每平方米 {why[0]} kg；如果是整行的，每块只有每平方米 {why[1]} kg"
        elif code == "total_weight_of_row":
            en = f"The column {name} is taken as the weight of the whole row, {why[1]} kg/m2 for one panel; as the weight of one panel it would be {why[0]} kg/m2"
            zh = f"{name} 一列按整行的重量读，每块每平方米 {why[1]} kg；如果是一块板的，每平方米要 {why[0]} kg"
        elif code == "size_column_used":
            en, zh = f"The column {name} is used as the {why[0]}; {others} {verb} not", f"{why[1]}用的是 {name} 一列，没有用 {_and_list(left, True)}"
        elif code == "size_by_cells":
            en = f"The column {name} holds the sizes of the panel in nearly every cell, so it is read as the size"
            zh = f"{name} 一列几乎每格都是几个相乘的尺寸，所以按尺寸读"
        else:                       # header_twice
            letters = [m.group(1) for m in (re.search(r"\(column ([A-Z]+)\)$", h) for h in left) if m]
            en = f"The header {name} stands over {len(left) + 1} columns: column {why[0]} is used, column{'s' if len(letters) > 1 else ''} {_and_list_of(letters)} {verb} not"
            zh = f"表头 {name} 有 {len(left) + 1} 列：用的是 {why[0]} 列，没有用 {'、'.join(letters)} 列"
        said.append(_assumption(code, [], en + ".", zh + "。", check=item["check"]))
    for item in settled.asked:
        code, columns = item["code"], item["columns"]
        if code == "several_quantity_columns" and item["parts"]:
            named, total = [f"{_cell_words(h)} ({pieces(h)})" for h in columns], sum(int(pieces(h).replace(",", "")) for h in columns)
            asked.append(_list_problem(
                "quantity", code, f"{len(columns)} columns count a part of the pieces each: {_and_list_of(named)}. The program packs one number per row. Add a column 'Qty' "
                f"with the pieces to pack together, for example the sum of these columns ({total:,} in all), and take the word for quantity out of their headers.",
                f"有 {len(columns)} 列各数一部分件数：{'、'.join(named)}。程序每行只按一个数装柜。请加一列“数量”，写要一起装的件数，例如这几列之和（合计 {total:,} 件），"
                "并把这几列表头里的“数量”去掉。", ", ".join(columns)))
        elif code == "several_quantity_columns":
            named = [f"{_cell_words(h)} ({pieces(h)}{', a hidden column' if h in hidden else ''})" for h in columns]
            # "Delivered" and "Balance Qty" count without the word for quantity as well: taking it out would not help
            en, zh = ((" and delete the others.", "，其余的列删掉。") if any(
                not _count_header(h) or _state_of(re.sub(r"qty|quantity|nos|pcs|数量|件数|数", "", _plain_header(h))) for h in columns) else
                      (", and delete the others or take the word for quantity out of their headers.", "，其余的列删掉，或把表头里的“数量”去掉。"))
            asked.append(_list_problem(
                "quantity", code, f"{len(columns)} columns give a number of pieces, and they differ: {_and_list_of(named)}. Which one counts the pieces to pack? Name that "
                f"column 'Qty'{en}",
                f"有 {len(columns)} 列都像件数，数字却不同：{'、'.join(named).replace(', a hidden column', '，隐藏的列')}。装柜按哪一列？请把那一列的表头写成“数量”{zh}",
                ", ".join(columns)))
        elif code == "quantity_of_one_floor":
            name, times = (_cell_words(h) for h in columns)
            asked.append(_list_problem(
                "quantity", "quantity_column_unclear", f"Are the pieces in the column {name} ({pieces(columns[0])} in all) already multiplied by {times}? If they are, name the "
                "column 'Total qty'. If they are not, add a column 'Total qty' with the product and name this one 'Qty per floor'.",
                f"{name} 一列的件数（合计 {pieces(columns[0])} 件）已经乘过 {times} 了吗？乘过的话，请把表头改成“总数量”；没有乘过，请加一列“总数量”写乘好的件数，"
                "并把这一列改成“每层数量”。", columns[0]))
        elif code == "several_weight_columns":
            asked.append(_list_problem(
                "weight", code, f"{len(columns)} columns give a weight, and they differ: {_and_list(columns)}. Which one is the weight of one panel as it is shipped? Name "
                "that column 'Unit Wt (kg)' and delete the others.",
                f"有 {len(columns)} 列都像重量，数字却不同：{_and_list(columns, True)}。哪一列是发货时一块板的重量？请把那一列写成“单重(kg)”，其余的列删掉。", ", ".join(columns)))
        else:
            (en, zh), differ = item["word"], item["differ"]
            asked.append(_list_problem(
                "size", code, f"{len(columns)} columns give the {en}{', and they differ' if differ else ''}: {_and_list(columns)}. Which one is the {en} of the whole panel (for a "
                "corner panel, its outer width and depth)? Keep that column and rename or delete the others.",
                f"有 {len(columns)} 列都像{zh}{'，数字却不同' if differ else ''}：{_and_list(columns, True)}。哪一列是整块板的{zh}（转角板写外形的宽和深）？请留下那一列，其余的改名或删掉。",
                ", ".join(columns)))
    return said, asked


def _and_list_of(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else list(words))


def _mark_of(m: Dict[str, Any]) -> str:
    """How a question names a row that was kept: its mark, else its name ("row 4" as the mark says nothing beside "Row 4")."""
    return str(m["name"] if re.fullmatch(r"row \d+", str(m["id"])) else m["id"])


# ---- a typical floor, and lists whose rows are crates -----------------------------------------------------------------
_FLOOR_WORD = r"(?:floors?|levels?|storeys?|stories|flrs?|towers?|blocks?|buildings?)"
_TYPICAL_RE = re.compile(rf"(?<![a-z])typ(?:ical|\.)?\s+(?!panel|unit|module|detail)(?:[a-z]+\s+)?{_FLOOR_WORD}(?![a-z])(?!\s+(?:height|h/t|to\s+floor))|"
                         rf"(?<![a-z]){_FLOOR_WORD}(?![a-z])\s*(?:\d+\s*)?(?:(?:to|and|&|,|/|-|–|~|through)\s*(?:{_FLOOR_WORD}\s*|l)?\d+\s*)*"
                         r"[(\[,:\-–]?\s*typ(?:ical|\.)?(?![a-z])(?!\s+(?:panel|unit|module|detail))|标准层")
_FOR_ONE_FLOOR_RE = re.compile(
    r"(?<![a-z])(?:(?:quantit(?:y|ies)|qty)(?![a-z])|(?:nos|pieces|panels|numbers?|figures)\s+(?:shown|given|listed|stated|above|below|are|is)(?![a-z]))"
    r"(?:(?!deliver|ship|install|stor|hoist|lift|max|more|most)[^.;])"
    rf"{{0,50}}?(?<![a-z])(?:per|(?:for|of|on)\s+(?:one|each|every|a|1))\s+(?:typical\s+|single\s+)?{_FLOOR_WORD}(?![a-z])(?!\s+per)"
    r"|(?:数量|件数|块数)(?:(?!不超过|最多|不多于|发货|送货|交货|到货)[^。；;]){0,20}?[每单一]\s*(?:个\s*)?(?:标准)?(?:层|栋|幢|楼|塔)|[每单一](?:标准)?(?:层|栋|幢)的?(?:板块)?(?:数量|件数|块数)(?!不)")
_FLOOR_COUNT_RE = re.compile(rf"(?<![\d.\-~])(\d{{1,3}})\s*(?:nos?\.?\s*)?(?:typ(?:ical|\.)?\s*)?(?:identical\s+)?{_FLOOR_WORD}(?![a-z])|共\s*(\d{{1,3}})\s*(?:个\s*)?(?:标准)?(?:层|栋|幢)")
_FLOOR_RANGE_RE = re.compile(r"(?<![a-z])(?:levels?|floors?|l|storeys?)\s*(\d{1,3})\s*(?:to|-|–|~|through)\s*(?:levels?|floors?|l)?\s*(\d{1,3})(?!\d)|(\d{1,3})\s*[~\-–至到]\s*(\d{1,3})\s*(?:层|楼|f)")


def _floors_of(line: str) -> Tuple[str, int]:
    """("all", 16) for "Quantities are per floor, 16 floors in total" and ("under", 12) for the heading "LEVEL 4 TO 15
    (TYPICAL, 12 FLOORS)": which quantities may be those of one floor, and for how many floors (0: not said). ("", 0) for any
    other line; "LEVEL 5 TO LEVEL 8" alone only says where the panels go."""
    low = _plain_header(line)
    for_one = _FOR_ONE_FLOOR_RE.search(low)
    if not for_one and not _TYPICAL_RE.search(low):
        return "", 0
    count, span = [int(next(g for g in m.groups() if g)) for m in _FLOOR_COUNT_RE.finditer(low)], _FLOOR_RANGE_RE.search(low)
    ends = [int(g) for g in span.groups() if g] if span else []
    return "all" if for_one else "under", max(count, default=0) or (abs(ends[1] - ends[0]) + 1 if ends else 0)


def _typical_floor(lines: Sequence[Tuple[Optional[int], str]], kept: Sequence[_Kept], marks: Sequence[str], row_of: Any,
                   column: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(said, asked) about lines that speak of one typical floor. 8 panels under "TYPICAL, 12 FLOORS" are 8 or 96, and the
    list does not say which. Only when all the quantities can be divided by the floors are they taken as the pieces of all."""
    said, asked = [], []
    spoken = [(row, line, *_floors_of(line)) for row, line in lines]
    for n, (row, line, which, floors) in enumerate(spoken):
        if not which:
            continue
        first = kept[0] if kept else None
        above = row is None or first is None or (row_of(first.at) or 0) > row
        until = next((r for r, _l, w, _f in spoken[n + 1:] if r and row and r > row and w != "all"), None) if which == "under" and not above else None
        under = [(k, mark) for k, mark in zip(kept, marks) if which == "all" or above or not row or ((row_of(k.at) or 0) > row and (until is None or (row_of(k.at) or 0) < until))]
        if not under:
            under = list(zip(kept, marks)) if which == "all" else []
        counted = [(k.pieces, mark) for k, mark in under if k.pieces > 0]
        if not counted or floors == 1:
            continue
        where, where_zh = (f"Row {row}", f"第 {row} 行") if row else ("The title", "标题")
        low = _plain_header(line)
        one, one_zh = ("tower", "栋") if re.search(r"tower|block|building|[栋幢塔]", low) and not re.search(r"floor|level|storey|层", low) else ("floor", "层")
        its, its_zh = ("The quantities", "数量") if which == "all" else ("The quantities under it", "它下面的数量")
        shown = ", ".join(f"{_cell_words(mark)}: {pieces:,}" for pieces, mark in counted[:3]) + (" ..." if len(counted) > 3 else "")
        words = _cell_words(line, 90)
        if floors and all(pieces % floors == 0 for pieces, _mark in counted):
            said.append(_assumption("quantity_of_all_floors", [row], f"{where} says {words}. {its} ({shown}) are taken as the pieces of all {floors} {one}s, not of one.",
                                    f"{where_zh}写着 {words}。{its_zh}（{shown}）按全部 {floors} {one_zh}的件数算，不是一{one_zh}的。", check=True))
            continue
        times, times_zh = (f"all {floors} {one}s", f"全部 {floors} {one_zh}") if floors else (f"all the {one}s", f"全部各{one_zh}")
        pieces, mark = counted[0]
        example = (f", for {_cell_words(mark)} {pieces:,} x {floors} = {pieces * floors:,}",
                f"，例如 {_cell_words(mark)} 写 {pieces:,} × {floors} = {pieces * floors:,}") if floors else ("", "")
        asked.append({**_list_problem(
            "quantity", "quantity_of_typical_floor", f"{where} says {words}. Are {its[:1].lower() + its[1:]} ({shown}) for one {one} or for {times}? If they are for one {one}, write the "
            f"pieces of {times}{example[0]}. Then name the column {_cell_words(column)} 'Total qty'. If they are for {times} already, only name it so.",
            f"{where_zh}写着 {words}。{its_zh}（{shown}）是一{one_zh}的，还是{times_zh}的？如果是一{one_zh}的，请写成{times_zh}的件数{example[1]}，再把 {_cell_words(column)} 的表头改成“总数量”；"
            "如果已经是全部的，只改表头就行。", ", ".join(str(p) for p, _m in counted[:3])), "row": row})
    return said, asked[:3]


_CRATE_NO_RE = re.compile(r"(?:crate|case|box|package|pkg|pallet|stillage|rack|bundle|carton|ctn)s?\s*(?:nos?|numbers?|ids?|refs?|marks?|#)?\.?|(?:木?箱|包|托盘?|架)\s*(?:号|编号|序号)")
#: no panel is that thick; a crate or a stillage with panels in it is
CRATE_MIN_MM = 500.0


def _rows_are_crates(headers: Sequence[str], colmap: Dict[str, str], cargo: Sequence[Dict[str, Any]], kept: Sequence[_Kept], out: Sequence[Dict[str, Any]],
                     row_of: Any) -> Optional[Dict[str, Any]]:
    """A packing list by crate: "Crate No. | Description | Qty | L | W | H | G.W." with another crate in every row. Size and
    weight are the crate's and the quantity is the panels in it, so 2 crates with 10 panels were planned as 10 crates."""
    raw = {std: h for h, std in colmap.items()}
    weight, count = raw.get("weight_kg") or raw.get("total_weight_kg"), raw.get("quantity")
    crate = next((h for h in headers if h and h != count and _CRATE_NO_RE.fullmatch(_plain_header(h)) and not _count_header(h)), None)
    if not crate or not weight or not count or not kept or not any(k.pieces > 1 for k in kept) or _weight_says(weight) == "one":
        return None
    numbers = [_cell_string(r.get(crate)) if _written(r.get(crate)) else "" for r in cargo]
    marked = any(std in ("id", "part_no") and h != crate and _norm_header(h) not in _SERIAL_KEYS for h, std in colmap.items())
    thick = all(min(float(m[k]) for k in _SIZE_KEYS) >= CRATE_MIN_MM for m in out)
    if not all(numbers) or len(set(numbers)) < len(numbers) or marked and not thick:
        return None
    n = next(n for n, k in enumerate(kept) if k.pieces > 1)
    k, m = kept[n], out[n]
    size, one = " x ".join(_plain(float(m[key])) for key in _SIZE_KEYS), k.written if raw.get("weight_kg") else k.kg
    where, where_zh = _label(row_of(k.at), str(cargo[n].get(crate)))
    return {**_list_problem(
        "quantity", "rows_are_crates", f"{where} gives {k.pieces:,} pieces, {size} mm and {_plain(one)} kg, and the column {_cell_words(crate)} has another number in every row. Is "
        f"each row one crate? If size and weight are those of the crate, write 1 under {_cell_words(count)} in every row: then the crate is the piece. If they are those of one "
        f"panel, change the header {_cell_words(weight)} to 'Unit Wt (kg)'.",
        f"{where_zh}写的是 {k.pieces:,} 件、{size} mm、{_plain(one)} kg，而 {_cell_words(crate)} 一列每行的号都不同。每一行是不是一个箱（架）？如果尺寸和重量是整箱的，请把 {_cell_words(count)} "
        f"一列每行都写 1，按箱算件数；如果是一块板的，请把 {_cell_words(weight)} 的表头改成“单重(kg)”。", k.pieces), "row": row_of(k.at)}


def _unit_notes(rows: Sequence[Dict[str, Any]], units: Sequence[Dict[str, Any]], conversions: Dict[str, List[Tuple[Optional[int], str]]],
                stated: Dict[str, Tuple[float, Optional[int], str]], by_title: Dict[str, List[str]], bare: Iterable[str]) -> List[Dict[str, Any]]:
    """Units that a cell or a title gave, and columns that name none. ``rows``: the rows that are cargo; ``bare``: the weight
    columns with a figure that was read without a unit of its own."""
    found: List[Dict[str, Any]] = []
    if conversions:
        items = [pair for pairs in conversions.values() for pair in pairs]
        at = [n for n, _text in items]
        en, zh = _rows_text([n for n in dict.fromkeys(at)] if any(at) else at)
        examples = "; ".join(pairs[0][1] for pairs in conversions.values())
        found.append(_assumption("cell_unit_converted", at, f"Units written in the cells were used ({en}), for example {examples}.",
                                 f"按格子里写的单位换算（{zh}），例如 {examples}。"))
    for key, columns in by_title.items():
        factor, row, words = stated[key]
        unit = _UNIT_NAMES.get((key, factor), f"x{factor:g}")
        where, where_zh = (f"Row {row}", f"第 {row} 行") if row else ("The title", "标题")
        found.append(_assumption("unit_from_title", [row], f"{where} says {_cell_words(words)}: {_and_list(columns)} {'name' if len(columns) > 1 else 'names'} no unit and "
                                 f"{'are' if len(columns) > 1 else 'is'} read as {unit}.",
                                 f"{where_zh}写着 {_cell_words(words)}：{_and_list(columns, True)} 没有写单位，按 {unit} 读。"))
    for key, has_unit in (("to_mm", _header_has_length_unit), ("to_kg", _header_has_weight_unit)):
        silent: Dict[float, List[str]] = {}
        for u in units:
            if key not in u or has_unit(u["column"]) or u["column"] in by_title.get(key, ()):
                continue
            cells = [r.get(u["column"]) for r in rows if _written(r.get(u["column"]))]
            if u["column"] in bare if key == "to_kg" else cells and not all(_CELL_UNIT_RE.search(str(c)) for c in cells):
                silent.setdefault(float(u[key]), []).append(_cell_words(u["column"]))
        for factor, columns in silent.items():
            unit, many = _UNIT_NAMES.get((key, factor), f"x{factor:g}"), len(columns) > 1
            found.append(_assumption("unit_assumed", [], f"The column{'s' if many else ''} {', '.join(columns)} name{'' if many else 's'} no unit: read as {unit}.",
                                     f"{'、'.join(columns)} 没有写单位：按 {unit} 读。"))
    return found


class _Kept:
    """A row that is cargo, for the checks against the totals of the list: its place, pieces and kg as read, the mass it
    would have if the weight column meant the other thing (``written``: the figure of the column as it stands for a weight
    of one piece, quantity x figure for a weight of the row), and its face in m2 when it is a flat panel."""
    __slots__ = ("at", "pieces", "kg", "written", "area", "thin")

    def __init__(self, at: int, pieces: int, kg: float, written: float, area: Optional[float], thin: float = 0.0) -> None:
        self.at, self.pieces, self.kg, self.written, self.area, self.thin = at, pieces, kg, written, area, thin


def _near(a: float, b: float, slack: float = 0.0) -> bool:
    return abs(a - b) <= max(0.002 * max(abs(a), abs(b)), 0.5, slack)


def _check_totals(rows: Sequence[Dict[str, Any]], kept: Sequence[_Kept], summary_at: Iterable[int], std_to_raw: Dict[str, str], number_of: Any,
                  factor_of: Dict[str, float], stated: Sequence[Tuple[Optional[int], str]], cell_units: Dict[str, float] = {}) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], bool]:
    """The list's own totals against the rows read, in pieces and in kg. (differences to show, a question, whether a total
    shows that the weights are read right). A mass that is the plain sum of the weight column, and not quantity x weight,
    says that the column holds the weight of the whole row: "Weight (kg)" 1,800 for 4 panels was planned as 7,200 kg
    although the total row gave the right 4,920 kg. The program does not divide on its own: a person says what it is."""
    unit_h, total_h, count_h = std_to_raw.get("weight_kg"), std_to_raw.get("total_weight_kg"), std_to_raw.get("quantity")
    places = sorted(summary_at)
    pieces, mass, plain, before = [0], [0.0], [0.0], [0]
    for k in kept:
        pieces.append(pieces[-1] + k.pieces)
        mass.append(mass[-1] + k.kg)
        plain.append(plain[-1] + k.written)
        before.append(k.at)
    count_at = {at: sum(1 for k in kept if k.at < at) for at in [0, *places]}
    whole = (pieces[-1], mass[-1], plain[-1])
    notes: List[Dict[str, Any]] = []
    question: Optional[Dict[str, Any]] = None
    proved = False
    checks: List[Tuple[Optional[int], str, Optional[int], List[Tuple[float, float]], List[Tuple[int, float, float]], bool]] = []
    for n, i in enumerate(places):
        r = rows[i - 1]
        label = " ".join(str(v) for v in r.values() if isinstance(v, str)).lower()
        said_count, said_kg = _stated_total(label)
        state, count = _quantity_cell(r.get(count_h)) if count_h else ("missing", 0)
        masses: List[Tuple[float, float]] = []
        for h in (total_h, unit_h):
            if h and _measure(r.get(h), _CELL_KG)[0] == "ok":
                _state, value, own = _measure(r.get(h), _CELL_KG)
                factor = own or factor_of.get(h, 1.0)
                masses.append((value * factor, _half_step(r.get(h)) * factor))
                if not own and h in cell_units:
                    masses.append((value * cell_units[h], _half_step(r.get(h)) * cell_units[h]))      # a bare total under "992 lb"
                if not own and factor == 1.0 and value < 1000.0:
                    masses.append((value * 1000.0, _half_step(r.get(h)) * 1000.0))       # the total in tonnes under a column in kg
        if re.search(r"weight|(?<![a-z])wt(?![a-z])|mass|重", label) and not masses:
            # "Total weight (kg) | 4920": the figure stands wherever there was room, also under the quantity
            lone = [v for v in r.values() if _is_number_cell(v) and _written(v)]
            if len(lone) == 1:
                value = _measure(lone[0], _CELL_KG)
                masses, state = [(value[1] * (_header_weight_unit(label) or 1.0), 0.5)] if value[0] == "ok" else [], "missing"
        if not masses and said_kg:
            masses = [(said_kg, 0.5)]
        end = count_at[i]
        scopes = [(pieces[end] - pieces[s], mass[end] - mass[s], plain[end] - plain[s]) for s in dict.fromkeys(count_at[j] for j in [0, *places[:n]]) if s < end]
        checks.append((number_of(i), label, count if state == "ok" else said_count, masses, [*scopes, whole], False))
    for row, line in stated:
        said_count, said_kg = _stated_total(line)
        if said_count is not None or said_kg is not None:
            checks.append((row, line.lower(), said_count, [(said_kg, 0.5)] if said_kg else [], [whole], True))
    in_rows = [c for c in checks if not c[5]]
    grand = [c for c in in_rows if re.search(r"grand|总计|总合计", c[1])] or [c for c in in_rows if not re.search(r"sub|小计", c[1])]
    if not grand:
        grand = [c for c in checks if c[5]]
    for check in checks:
        row, _label_text, count, masses, scopes, _titled = check
        where, where_zh = (f"row {row}", f"第 {row} 行") if row else ("the total row", "合计行")
        same = [s for s in scopes if count is not None and s[0] == count]
        last = len(grand) == 1 and check is grand[0]        # one total for the list: a difference is shown, not decided
        if count is not None and not same and count_h and kept and last:
            notes.append(_assumption("total_row_differs", [row], f"The total in {where} says {count:,} pieces, but the rows read add up to {whole[0]:,}. Check the list.",
                                     f"{where_zh}写的是 {count:,} 件，但读到的各行加起来是 {whole[0]:,} 件。请核对清单。", check=True))
        if not masses or not kept:
            continue
        use = same or scopes
        if any(_near(v, s[1], half) for v, half in masses for s in use):
            proved = proved or any(_near(v, s[1], half) and not _near(s[1], s[2], 0.02 * s[1]) for v, half in masses for s in use)
            continue
        line = next((v for v, half in masses for s in use if _near(v, s[2], half) and not _near(s[1], s[2], 0.02 * s[1])), None)
        column = unit_h or total_h
        if line is not None and (question or unit_h and total_h):
            continue                # quantity x unit weight = total weight in the rows themselves
        if line is not None:
            said = _plain(round(line, 1))
            named, by_area = _weight_says(column) == "one", _weights_by_area(kept)
            if unit_h and named and by_area and by_area[0][1] <= 1.3 * by_area[0][0] and by_area[1][1] > 1.8 * by_area[1][0]:
                # "Unit Wt (kg)" with every column added up in the last row: the header and the kg per m2 agree on one piece
                notes.append(_assumption("total_weight_differs", [row], f"The total in {where}, {said} kg, is the plain sum of the column {_cell_words(column)} and not the "
                                         f"weight of all pieces, which is {_plain(round(whole[1], 1))} kg.",
                                         f"{where_zh}的合计 {said} kg 是 {_cell_words(column)} 一列直接相加，不是全部件数的重量；全部件数是 {_plain(round(whole[1], 1))} kg。", check=True))
            elif unit_h:
                question = _list_problem(
                    "weight", "weight_column_unclear", f"Are the weights in the column {_cell_words(column)} for one piece or for the whole row? The total in {where}, {said} kg, "
                    f"is the plain sum of the column; as the weight of one piece the list weighs {_plain(round(whole[1], 1))} kg. If they are for the whole row, name the column "
                    "'Total Wt (kg)'. If they are for one piece, " + ("" if named else "name it 'Unit Wt (kg)' and ") + "correct the total.",
                    f"{_cell_words(column)} 一列是单件重量，还是整行的重量？{where_zh}的合计 {said} kg 正好是这一列直接相加；按单件重量算，全部是 {_plain(round(whole[1], 1))} kg。"
                    "如果是整行的重量，请把表头改成“总重(kg)”；如果是单件重量，请" + ("" if named else "改成“单重(kg)”，并") + "改正合计。", column)
            else:
                question = _list_problem(
                    "weight", "weight_column_unclear", f"Are the weights in the column {_cell_words(column)} for the whole row or for one piece? The total in {where}, {said} kg, "
                    f"is quantity x weight added up, but the rows themselves add up to {_plain(round(whole[1], 1))} kg. If they are for one piece, name the column "
                    "'Unit Wt (kg)'. If they are for the whole row, correct the total.",
                    f"{_cell_words(column)} 一列是整行的重量，还是单件重量？{where_zh}的合计 {said} kg 等于“数量 × 重量”相加，而各行直接相加是 {_plain(round(whole[1], 1))} kg。"
                    "如果是单件重量，请把表头改成“单重(kg)”；如果是整行的重量，请改正合计。", column)
        elif last:
            value = min(masses, key=lambda x: abs(x[0] - whole[1]))[0]
            notes.append(_assumption("total_weight_differs", [row], f"The total in {where} says {_plain(round(value, 1))} kg, but the rows read add up to "
                                     f"{_plain(round(whole[1], 1))} kg. Check the list.",
                                     f"{where_zh}写的是 {_plain(round(value, 1))} kg，但读到的各行加起来是 {_plain(round(whole[1], 1))} kg。请核对清单。", check=True))
    return notes, question, proved


def _weights_by_area(kept: Sequence[_Kept]) -> Optional[Tuple[List[float], List[float]]]:
    """kg per m2 of the flat panels, lightest and heaviest, with the weights taken as those of one piece and as those of
    the row. None when there is nothing to compare: one panel, or the same quantity in every row."""
    panels = [(k.written / k.area, k.pieces) for k in kept if k.area and k.written > 0 and k.pieces > 0]
    if len({n for _kg, n in panels}) < 2:
        return None
    one, row = sorted(kg for kg, _n in panels), sorted(kg / n for kg, n in panels)
    return [one[0], one[-1], len(one)], [row[0], row[-1]]


def _weights_of_rows(kept: Sequence[_Kept], column: str) -> Optional[Dict[str, Any]]:
    """The same question when the list has no total: panels of one facade weigh about the same per m2. When that holds only
    if the weights are divided by the quantity, the column holds the weight of the whole row."""
    found = _weights_by_area(kept)
    if not found:
        return None
    (light, heavy, n), (light_row, heavy_row) = found
    if n < 3 or heavy_row > 1.15 * light_row or heavy < 1.8 * light or light_row < 10.0:
        return None
    ones, rows = f"{_plain(round(light))} to {_plain(round(heavy))}", f"{_plain(round(light_row))} to {_plain(round(heavy_row))}"
    return _list_problem(
        "weight", "weight_column_unclear", f"Are the weights in the column {_cell_words(column)} for one piece or for the whole row? They rise with the quantity: as the weight of "
        f"one piece the panels weigh {ones} kg/m2, as the weight of the row all of them weigh {rows} kg/m2. If they are for the whole row, name the column 'Total Wt (kg)'. "
        "If they are for one piece, name it 'Unit Wt (kg)' and add a total row with the weight of all pieces.",
        f"{_cell_words(column)} 一列是单件重量，还是整行的重量？数字随数量一起变大：按单件算，每平方米 {ones.replace(' to ', '-')} kg；按整行算，都是每平方米 {rows.replace(' to ', '-')} kg。"
        "如果是整行的重量，请把表头改成“总重(kg)”；如果是单件重量，请改成“单重(kg)”，并加一行合计，写全部件数的总重。", column)


def _weights_tested(kept: Sequence[_Kept], out: Sequence[Dict[str, Any]], unit_h: Optional[str], row_h: Optional[str], part: Optional[Tuple[str, Dict[int, float]]],
                    row_of: Any, stopped: Iterable[int] = ()) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(a remark, a question) after the weight of every flat panel was held against the size of its face. "Weight (kg)" 4,950
    for 12 panels of 1500 x 3900 mm is 846 kg/m2, heavier than stone, and 71 when it is the weight of the row: asked. A
    header that says which of both it is ("Unit Wt", "Row Wt") is taken at its word, and the odd figure is only shown.
    ``part``: (header, position -> kg) of the glass or the frame, which weighs no more than its panel. ``stopped``: rows
    (positions in ``out``) that have a question of their own already."""
    column = unit_h or row_h
    flat = [(n, k, k.kg / k.pieces) for n, k in enumerate(kept) if k.area and k.kg > 0 and k.pieces > 0]
    odd = [(n, k, one) for n, k, one in flat if not _ordinary_weight(one, k.area, k.thin)]
    if column and not odd:
        for n, k in enumerate(kept):            # 1400 x 390 x 200 with 386 kg, a height of 3900 typed as 390
            volume = math.prod(float(out[n][key]) / 1000.0 for key in _SIZE_KEYS)
            if not k.area and k.pieces > 0 and n not in stopped and volume > 0 and k.kg / k.pieces / volume > STONE_KG_PER_M3:
                (where, where_zh), size = _label(row_of(k.at), _mark_of(out[n])), " x ".join(_plain(float(out[n][key])) for key in _SIZE_KEYS)
                one = _plain(round(k.kg / k.pieces, 1))
                return _assumption("weight_per_area_odd", [row_of(k.at)], f"{where}: {one} kg for one piece of {size} mm is heavier than solid stone. Check the weight and the sizes.",
                                   f"{where_zh}：{size} mm 的一件重 {one} kg，比实心石材还重。请核对重量和尺寸。", check=True), None
    if not column or not odd:
        return None, None

    def other(k: _Kept, one: float) -> float:
        return one / k.pieces if unit_h else k.kg               # the same figure read the other way

    settled = _weight_says(column) == "one" or bool(_SAYS_ROW_RE.search(_plain_header(column))) or all(      # 480 kg/m2 at 200 mm is concrete
        k.thin and 1500.0 <= one / k.area / (k.thin / 1000.0) <= STONE_KG_PER_M3 for _n, k, one in odd)
    n, k, one = next((x for x in odd if x[1].pieces > 1), odd[0])
    where, where_zh = _label(row_of(k.at), _mark_of(out[n]))
    per_m2, figure = _plain(round(one / k.area, 1 if one / k.area < 10 else 0)), _plain(round(one, 1))
    face = " x ".join(_plain(float(x)) for x in sorted((float(out[n][key]) for key in _SIZE_KEYS), reverse=True)[:2])
    if k.pieces > 1 and not (unit_h and row_h) and not settled and all(_ordinary_weight(other(x, w), x.area, x.thin) for _n, x, w in flat):
        that, that_m2 = _plain(round(other(k, one), 1)), _plain(round(other(k, one) / k.area))
        name = _cell_words(column)
        lighter = part[1].get(k.at, 0.0) > one if part else False
        with_part = (f", less than its {_cell_words(part[0])} of {_plain(part[1][k.at])} kg",
                f"，比 {_cell_words(part[0])} 的 {_plain(part[1][k.at])} kg 还轻") if part and lighter else ("", "")
        if unit_h:
            readings = (f"as the weight of one panel, {name} gives {per_m2} kg/m2 ({figure} kg for {face} mm), and as the weight of the whole row {that_m2} kg/m2 ({that} kg for each of "
                        f"the {k.pieces:,} panels)", f"按一块板的重量，{name} 是每平方米 {per_m2} kg（{face} mm 的板 {figure} kg）；按整行的重量，每平方米 {that_m2} kg（{k.pieces:,} 块，每块 {that} kg）")
        else:
            readings = (f"as the weight of the whole row, {name} gives {per_m2} kg/m2 ({figure} kg for each of the {k.pieces:,} panels{with_part[0]}), and as the weight of one panel "
                        f"{that_m2} kg/m2 ({that} kg)", f"按整行的重量，{name} 是每平方米 {per_m2} kg（{k.pieces:,} 块，每块 {figure} kg{with_part[1]}）；按一块板的重量，每平方米 {that_m2} kg（{that} kg）")
        return None, {**_list_problem(
            "weight", "weight_column_unclear", f"{where}: {readings[0]}. Which one is it? If it is the weight of one panel, name the column 'Unit Wt (kg)'. If it is the weight of "
            "all panels of the row, name it 'Row Wt (kg)'.",
            f"{where_zh}：{readings[1]}。是哪一种？如果是一块板的重量，请把表头改成“单重(kg)”；如果是整行所有板的重量，请改成“整行重量(kg)”。", column), "row": row_of(k.at)}
    odd = [x for x in odd if x[0] not in stopped]
    if not odd:
        return None, None
    n, k, one = max(odd, key=lambda x: max(x[2] / x[1].area / ORDINARY_KG_PER_M2[1], ORDINARY_KG_PER_M2[0] / max(x[2] / x[1].area, 0.001)))
    where, where_zh = _label(row_of(k.at), _mark_of(out[n]))
    per_m2 = _plain(round(one / k.area, 1 if one / k.area < 10 else 0))
    face = " x ".join(_plain(float(x)) for x in sorted((float(out[n][key]) for key in _SIZE_KEYS), reverse=True)[:2])
    more = (f" {len(odd)} rows are like that.", f"共有 {len(odd)} 行这样。") if len(odd) > 1 else ("", "")
    low, high = (_plain(x) for x in ORDINARY_KG_PER_M2)
    return _assumption("weight_per_area_odd", [row_of(x.at) for _n, x, _w in odd],
            f"{where}: {_plain(round(one, 1))} kg for one panel of {face} mm is {per_m2} kg/m2. Facade panels "
                       f"usually weigh {low} to {high} kg/m2: check the weight, the sizes and their units.{more[0]}",
                       f"{where_zh}：{face} mm 的一块板 {_plain(round(one, 1))} kg，合每平方米 {per_m2} kg。幕墙板块一般每平方米 {low}-{high} kg，请核对重量、尺寸和单位。{more[1]}", check=True), None


def _decimal_commas(rows: Sequence[Dict[str, Any]], headers: Sequence[str],
                    stated: Dict[str, Tuple[float, Optional[int], str]]) -> Tuple[Sequence[Dict[str, Any]], List[Dict[str, Any]]]:
    """Columns in which a comma is the decimal sign: other cells of the list show it ("0,45", "1,5"), or read as thousands
    the size or the weight could not be a piece ("3,875" under "Height (m)" is no 3,875 m). Their cells are marked, not
    rewritten. ``stated``: units that a title gives."""
    seen: Dict[str, Tuple[bool, bool, List[str], List[str], List[bool], List[bool]]] = {}
    for h in headers:
        std = (_field_of(h) or ("",))[0] if h else ""
        cells = [v for v in (r.get(h) for r in rows if r) if isinstance(v, str) and "," in v] if h else []
        if not (std and _is_measure(std)) and not (cells and all(re.search(r"\d\s*[x×*✕]\s*\d", _cell_string(v)) for v in cells)):
            continue                # neither a size or a weight, nor a column like 规格 whose cells join sizes
        tokens = [(t, v) for v in cells for t in re.findall(r"\d[\d.,]*\d", _cell_string(v)) if "," in t]
        if not tokens:
            continue
        weighs = std in ("weight_kg", "total_weight_kg")
        named = (_header_weight_unit(h) if weighs else _header_length_unit(h)) or stated.get("to_kg" if weighs else "to_mm", (1.0,))[0]
        low, high = (0.0, 100000.0) if weighs else (MIN_FACE_MM, MAX_SIZE_MM)
        both = [(t, v) for t, v in tokens if re.fullmatch(r"[1-9]\d{0,2},\d{3}", t)]

        def fits(sign: str) -> List[bool]:
            """Whether each "3,875" could be a panel, read as thousands ("") or with decimals ("."): up to 100 t, 20 mm to 30 m."""
            table = _CELL_KG if weighs else _CELL_MM
            return [low <= float(t.replace(",", sign)) * (table.get(re.sub(r".*\d\s*", "", _cell_string(v)).strip(". "), 0.0) or named) <= high for t, v in both]

        seen[h] = (any(re.fullmatch(r"\d+,(?:\d{1,2}|\d{4,})|0,\d+|\d{1,3}(?:\.\d{3})+,\d+", t) for t, _v in tokens),
                   any(re.fullmatch(r"\d{1,3}(?:,\d{3}){2,}(?:\.\d+)?|\d{1,3}(?:,\d{3})+\.\d+", t) for t, _v in tokens),
                   cells, [v for _t, v in both], fits(""), fits("."))
    decimal_file = any(x[0] for x in seen.values()) and not any(x[1] for x in seen.values())
    flagged: Dict[str, str] = {}            # header -> a cell that would have been read as thousands
    for h, (decimal, thousands, _cells, both_cells, in_thousands, with_decimals) in seen.items():
        if thousands:
            continue
        if not both_cells:
            read = decimal
        elif decimal:
            read = any(with_decimals) or not any(in_thousands)
        else:
            read = all(with_decimals) and (decimal_file or not any(in_thousands))
        if read:
            flagged[h] = both_cells[0] if both_cells else ""
    if not flagged:
        return rows, []
    if decimal_file:
        # the other columns of such a list: "4,000" pieces are 4, and "1.500" mm are 1,500
        for h in headers:
            std = (_field_of(h) or ("",))[0] if h else ""
            sign = r"\s*\d{1,3},\d{3}(?!\d)" if std == "quantity" else r"\s*[1-9]\d{0,2}(?:\.\d{3})+(?![\d.])" if std and _is_measure(std) else ""
            cells = [v for v in (r.get(h) for r in rows if r) if isinstance(v, str) and re.match(sign, v)] if sign and h not in flagged else []
            if cells:
                flagged[h] = cells[0]
    marked = [{**r, **{h: _DecimalComma(r[h]) for h in flagged if isinstance(r.get(h), str)}} if r else r for r in rows]
    shown = [(h, c) for h, c in flagged.items() if c]
    if not shown:
        return marked, []
    def value(h: str, cell: str) -> str:
        """The first number of the cell as it is read now."""
        return f"{float(re.findall(r'[0-9.]+', _cell_string(_DecimalComma(cell)))[0]):.10g}"

    en, zh = (sep.join(form.format(_cell_words(c), _cell_words(h), value(h, c)) for h, c in shown[:3]) for sep, form in (
        (", ", "{0} in the column {1} is read as {2}"), ("，", "{1} 一列的 {0} 读作 {2}")))
    return marked, [_assumption("decimal_comma", [], f"The list writes its decimals with a comma: {en}.", f"清单用逗号作小数点：{zh}。")]


def rows_to_ir(
    rows: Sequence[Dict[str, Any]],
    *,
    headers: Optional[Sequence[Any]] = None,
    source: str = "dict",
    source_path: str = "",
    profile_hint: str = "generic_table",
    row_numbers: Optional[Sequence[int]] = None,
    merged_cells: Sequence[Dict[str, Any]] = (),
    sheet: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """字典行列表 → MaterialTableIR（同时兼容现有 materials API）。

    row_numbers: the sheet row of each input row, when the caller read a sheet; recorded in last_reading().
    merged_cells: quantity and total-weight cells merged over several rows ({"column", "rows", "value", "at"}): whether the
    number counts for each row or for all of them together is a question to a person (see _fill_merged).
    sheet: what the reader of a file knows besides the cells (see _read_sheet): "repeated", "hidden_rows" and "struck" (input
    positions of rows that repeat the header, are hidden or struck through), "hidden" (headers of hidden columns), "title" and "notes" ((row, text) of
    the lines above and under the table), "side_by_side" ((columns, first and last input position) of lists that stand next
    to each other), "said" and "asked" (what reading the layout left to say or to ask)."""
    global _LAST_CLEAN_STATS, _LAST_READING
    _LAST_READING = {}
    clean_stats: Dict[str, int] = {
        "n_input_rows": 0,
        "n_kept": 0,
        "n_skip_empty_name": 0,
        "n_skip_noise_name": 0,
        "n_skip_zero_qty": 0,
        "n_skip_zero_placeholder": 0,
        "n_skip_summary_row": 0,
        "n_missing_weight": 0,
        "n_invalid_quantity": 0,
    }
    if not rows:
        _LAST_CLEAN_STATS = {**clean_stats, "n_skipped_total": 0}
        if headers is not None:
            colmap = build_column_map(list(headers))
            nothing = _list_problem("list", "no_rows", "The list has a header but no rows with panels under it.", "清单只有表头，下面没有板块行。")
            _LAST_READING = _reading_record(headers, colmap, [], [], problems=(sheet or {}).get("asked") or (),
                                            whole=[nothing] if colmap else _missing_columns(headers, colmap, [], None))
        return []

    if headers is None:
        # 保留首次出现顺序
        seen: List[str] = []
        for r in rows:
            for k in r.keys():
                if k not in seen:
                    seen.append(str(k))
        headers = seen
    if any(isinstance(h, str) and h != h.strip() for h in headers):         # " Qty" in a row of an API caller is the column Qty
        rows = [{(k.strip() if isinstance(k, str) else k): v for k, v in r.items()} for r in rows]

    layout = sheet or {}
    title = list(layout.get("title") or ())
    stated = _stated_units([*title, *(layout.get("notes") or ())])
    rows, packed, unit_asks, units_read = _spread_units([str(h or "").strip() for h in headers], rows)
    rows, comma_notes = _decimal_commas(rows, [str(h or "").strip() for h in headers], stated)
    settled = _settle_columns(headers, rows, layout.get("hidden") or (), packed)
    if unit_asks:               # the quantity is in m2 or in pairs: one question about the column, and none about each row
        settled.colmap = {h: std for h, std in settled.colmap.items() if std != "quantity"}
        settled.said, settled.asked = ([x for x in items if not x["code"].startswith(("quantity", "several_quantity", "packages"))] for items in (settled.said, settled.asked))
    colmap = settled.colmap
    rows = _with_product(rows, settled.product) if "quantity" in colmap.values() else rows
    # reverse: std -> original header
    std_to_raw = {std: raw for raw, std in colmap.items()}
    # no name / description column: the mark is what the sheet calls the piece, so it is the name
    # (a mark column first; a column that only numbers the lines gives way to a part number; a type column is the last)
    id_raw = std_to_raw.get("id")
    serial_id = _norm_header(id_raw) in _SERIAL_KEYS if id_raw else False
    name_from = None
    if "name" not in std_to_raw:
        name_from = next((h for h in ((None if serial_id else id_raw), std_to_raw.get("part_no"), id_raw, std_to_raw.get("category"),
                                      std_to_raw.get("spec")) if h), None)
    if name_from is not None and name_from == std_to_raw.get("part_no"):
        id_raw = name_from
    pair_cols = [(raw, std[len(PAIR_PREFIX):].split(":")) for raw, std in colmap.items() if std.startswith(PAIR_PREFIX)]
    packs = settled.packs
    kept_rows: List[Optional[int]] = []
    summary_rows: List[Dict[str, Any]] = []
    by_title: Dict[str, List[str]] = {}         # the columns whose unit only the title gives

    # collect raw numeric series for unit inference
    def series(std: str) -> List[Optional[float]]:
        raw_h = std_to_raw.get(std)
        if not raw_h:
            return []
        # a cell that names its own unit says nothing about the unit of the column
        table = _CELL_KG if "weight" in std else _CELL_MM
        read = [_measure(r.get(raw_h), table) for r in rows]
        return [number if state == "ok" and factor is None else None for state, number, factor in read]

    def raw_cells(std: str) -> List[Any]:
        raw_h = std_to_raw.get(std)
        return [r.get(raw_h) for r in rows] if raw_h else []

    def length_scale(header: str, numbers: Sequence[Optional[float]], cells: Sequence[Any]) -> float:
        """The header's unit; else the cells' own; else the one that the title gives; else by the size of the numbers."""
        named = _header_length_unit(header)
        if named is not None:
            return named
        by_cells = _cells_length_scale(cells)
        plain = sorted(x for x in numbers if x is not None and x > 0)
        if by_cells and not (plain and plain[len(plain) // 2] * by_cells > MAX_SIZE_MM):
            return by_cells
        if "to_mm" in stated and plain:
            by_title.setdefault("to_mm", []).append(header)
            return stated["to_mm"][0]
        return _infer_length_scale(header, list(numbers))         # "4.2 m" in one cell and "4200" in the next: 4200 is no metres

    def weight_scale(std: str) -> float:
        header, numbers = std_to_raw.get(std, std), series(std)
        if _header_weight_unit(header) is None and "to_kg" in stated and any(numbers):
            by_title.setdefault("to_kg", []).append(header)
            return stated["to_kg"][0]
        counted = [n if state == "ok" else None for state, n in (_quantity_cell(r.get(std_to_raw["quantity"]), packs) for r in rows)] if "quantity" in std_to_raw else None
        return _infer_weight_scale(header, _for_one(header, numbers, counted))

    def unit_of_others(std: str) -> Optional[Tuple[float, Any]]:
        """(kg per unit, a cell that names it) when other cells of a weight column name a unit and neither the header nor the
        title does: "992 lb" in one row and a bare 794 in the next are two readings of the 794."""
        header = std_to_raw.get(std)
        if not header or _header_weight_unit(header) is not None or "to_kg" in stated:
            return None
        named = ((_measure(v, _CELL_KG), v) for v in raw_cells(std))
        return next(((factor, v) for (state, _number, factor), v in named if state == "ok" and factor and factor != 1.0), None)

    len_scale = {std: length_scale(std_to_raw.get(std, std), series(std), raw_cells(std))
                 for std in ("length_mm", "width_mm", "height_mm")}
    # "Width (cm) | Height (cm) | T": the one that names no unit is in the unit of the others when that makes a panel's size
    named_units = {std: _header_length_unit(h) for std, h in std_to_raw.items() if std in _SIZE_KEYS or std.startswith(PAIR_PREFIX)}
    for std in [k for k in _SIZE_KEYS if k in named_units and named_units[k] is None and std_to_raw[k] not in by_title.get("to_mm", ()) and not _cells_length_scale(raw_cells(k))]:
        units_beside = {u for k, u in named_units.items() if k != std}
        numbers = [x for x in series(std) if x]
        if len(units_beside) == 1 and None not in units_beside and numbers:
            beside = units_beside.pop()
            if beside is not None and MIN_FACE_MM <= min(numbers) * beside and max(numbers) * beside <= (1200.0 if (_field_of(std_to_raw[std]) or ("",))[0] in (THIRD_DIM, THICKNESS) else MAX_SIZE_MM / 2):
                len_scale[std] = beside
    # the size that a depth / thickness header gave: it may be thin, the other two are the face
    thin_key = next((k for k in _SIZE_KEYS if k in std_to_raw and (_field_of(std_to_raw[k]) or ("",))[0] in (THIRD_DIM, THICKNESS)), None)
    wt_scale, tw_scale = weight_scale("weight_kg"), weight_scale("total_weight_kg")
    beside_bare = {std: unit_of_others(std) for std in ("weight_kg", "total_weight_kg")}
    bare_read: set = set()              # weight columns with a figure that was read in the unit of its column
    like_others: List[Tuple[Optional[int], str, Any, Any]] = []        # weights without a unit, read in the unit of another cell
    # width, height and thickness but no length (W | H | D, 宽 高 厚, "W x H" and "Thk"): the longest of them is the length
    swapped = _height_used_as_length(colmap)
    no_length = swapped is not None or settled.face_in is not None

    # 合并尺寸列：先整表解析一遍，用所有数字一起推单位，避免逐行各推各的
    dims_raw_h = settled.sizes_in
    size_order = _size_signs(dims_raw_h) if dims_raw_h else ()
    dims_cells: List[Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]] = (
        [_sizes_of(r.get(dims_raw_h), 3) for r in rows] if dims_raw_h else []
    )
    dims_scale, third_scale = 1.0, 1.0
    if dims_raw_h:
        _flat = [x for tri, own in dims_cells if tri and not own for x in tri]
        dims_scale = length_scale(dims_raw_h, _flat, [r.get(dims_raw_h) for r in rows])
        if settled.third:
            _thirds = [_measure(r.get(settled.third), _CELL_MM) for r in rows]
            third_scale = length_scale(settled.third, [n if state == "ok" and f is None else None for state, n, f in _thirds], [r.get(settled.third) for r in rows])
    # two-dimension columns ("W x H (mm)": "1500 x 4200"), unit inferred over the whole column like the triple above
    pair_vals: Dict[str, List[Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]]] = {}
    pair_scale: Dict[str, float] = {}
    for raw_h, _fields in pair_cols:
        pair_vals[raw_h] = [_sizes_of(r.get(raw_h), 2) for r in rows]
        _flat = [x for p, own in pair_vals[raw_h] if p and not own for x in p]
        pair_scale[raw_h] = length_scale(raw_h, _flat, [r.get(raw_h) for r in rows])
    # "W 1200, H 2400, T 4" without units, or "W x H (mm)" and "Thk" 10: a thickness of 4 or 10 beside sizes in mm is in mm.
    # Only its small number said metres.
    for std in [k for k in _SIZE_KEYS if k in {thin_key, "height_mm"} and k in std_to_raw]:
        if len_scale[std] == 1000.0 and not _header_has_length_unit(std_to_raw[std]) and not _cells_length_scale(raw_cells(std)) and "to_mm" not in stated:
            plain = sorted(x for x in series(std) if x is not None and x > 0)
            others = [len_scale[k] for k in _SIZE_KEYS if k in std_to_raw and k != std] + list(pair_scale.values())
            if plain and plain[len(plain) // 2] >= 1.0 and others and all(f == 1.0 for f in others):
                len_scale[std] = 1.0
    if third_scale == 1000.0 and dims_scale == 1.0 and not _header_has_length_unit(settled.third or "") and "to_mm" not in stated and any(
            state == "ok" and n >= 1.0 for state, n, _f in (_measure(r.get(settled.third), _CELL_MM) for r in rows)):
        third_scale = 1.0
    size_columns = [h for std, h in std_to_raw.items() if std in _SIZE_KEYS or std == "__dims__" or std.startswith(PAIR_PREFIX)]

    out: List[Dict[str, Any]] = []
    kept: List[_Kept] = []
    problems: List[Dict[str, Any]] = []
    conversions: Dict[str, List[Tuple[Optional[int], str]]] = {}
    rounded: List[Tuple[Optional[int], str, int, float, float]] = []       # rows whose two weights differ by rounding
    sizes_said: List[Tuple[Sequence[str], Any, Tuple[float, ...], Tuple[float, float, float]]] = []        # how the first combined size was read
    dropped: List[Tuple[int, str, str]] = []            # (input position, why the loop left the row out, its label)
    summary_at: set = set()                             # input positions of the total rows
    wide_ones = 0                                       # panels wider than high, in a list without a length column
    repeated, struck = set(layout.get("repeated") or ()), set(layout.get("struck") or ())
    merged_at = {(c["column"], at): c for c in merged_cells if c.get("header") in (None, std_to_raw.get(c["column"]))
                 for at in c.get("at") or [i for i, n in enumerate(row_numbers or (), 1) if n in c["rows"]]}

    def number_of(i: int) -> Optional[int]:
        return row_numbers[i - 1] if row_numbers is not None and i - 1 < len(row_numbers) else None

    def problem(i: int, mark: str, field: str, value: Any, code: str, en: str, zh: str, **more: Any) -> None:
        head_en, head_zh = _label(number_of(i), mark)
        problems.append({"row": number_of(i), "mark": mark, "field": field, "value": None if value is None else str(value)[:80],
                         "code": code, "item": None, "text": head_en + en, "text_zh": head_zh + zh, **more})

    def convert(i: int, field: str, cell: Any, value: float, unit: str) -> None:
        conversions.setdefault(field, []).append((number_of(i), f"{_cell_words(cell)} = {_plain(value)} {unit}"))

    def mass_of(r: Dict[str, Any], pieces: int) -> Optional[float]:
        """The mass that a row gives, in kg: its total weight, or pieces x the weight of one."""
        for std, scale, times in (("total_weight_kg", tw_scale, 1), ("weight_kg", wt_scale, pieces)):
            state, number, factor = _measure(r.get(std_to_raw[std]), _CELL_KG) if std in std_to_raw else ("missing", 0.0, None)
            if state == "ok":
                return number * (factor or scale) * times
        return None

    sums = _sum_rows(rows, std_to_raw, size_columns, mass_of)

    # 汇总/小计行（整行品名，不误杀「合计架」类真货子串尾）
    _SUMMARY_EXACT = {
        "合计",
        "小计",
        "总计",
        "汇总",
        "总合计",
        "本页合计",
        "grand total",
        "subtotal",
        "total",
        "sum",
    }
    for i, r in enumerate(_checked(rows), 1):
        clean_stats["n_input_rows"] += 1
        got: Dict[str, Any] = {}
        for raw_h, std in colmap.items():
            got[std] = r.get(raw_h)
        row_no = row_numbers[i - 1] if row_numbers is not None and i - 1 < len(row_numbers) else None

        if i in repeated:
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "header_again", ""))
            continue
        summary = next((c for c in (got.get("name"), got.get("id")) if _reads_as_total(c)), None)
        sized = any(_cell_string(v) not in _NOTHING_WRITTEN for k, v in got.items() if v is not None and (      # a dash is no size
            k in ("length_mm", "width_mm", "height_mm", "__dims__") or k.startswith(PAIR_PREFIX)))
        if i in sums or summary is not None and not sized:
            clean_stats["n_skip_summary_row"] += 1
            summary_rows.append({"row": row_no, "text": sums[i] if i in sums else str(summary).strip()})
            summary_at.add(i)
            continue
        name = got.get("name") if name_from is None else r.get(name_from)
        if name is None or str(name).strip() == "" or str(name).strip("\u3000 \t") == "":
            # the mark (or the part number) is there and only the description is empty: the mark is the name
            mark_only = next((str(c).strip() for c in (got.get("id"), got.get("part_no")) if c is not None and str(c).strip()), "")
            has_data = any(got.get(k) not in (None, "") for k in got if k in ("weight_kg", "total_weight_kg", "__dims__", *_SIZE_KEYS) or k.startswith(PAIR_PREFIX))
            if not (mark_only and has_data):
                clean_stats["n_skip_empty_name"] += 1
                dropped.append((i, "no_name", mark_only))
                continue
            name = mark_only
        name_s = str(name).strip().strip("\u3000")
        # 噪声行：整行注释/占位（禁止用「表头」「跳过」等子串误杀真货名）
        weighed = any(_measure(got.get(k), _CELL_KG)[0] == "ok" for k in ("weight_kg", "total_weight_kg"))
        if name_s.startswith("//") or name_s.startswith("#") and not (weighed and re.fullmatch(r"#\s*[\w\-./]{1,20}", name_s)):
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "note", name_s))
            continue
        low_name = name_s.lower().strip()
        if low_name in (
            "nan",
            "none",
            "null",
            "-",
            "—",
            "n/a",
            "na",
            "header",
            "headers",
            "# comment",
            "comment",
            "备注",
            "备注行",
            "说明",
            "placeholder",
        ):
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "note", name_s))
            continue
        # 仅匹配整行或「注释:」类前缀，不匹配品名中含「表头/跳过」的真货
        if name_s in ("注释", "这是注释", "表头", "无效空行", "无效空行应跳过", "跳过"):
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "note", name_s))
            continue
        if name_s.startswith("注释") and (
            len(name_s) <= 2 or name_s[2] in (":", "：", " ", "\t", "-")
        ):
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "note", name_s))
            continue
        if name_s.startswith("这是注释"):
            clean_stats["n_skip_noise_name"] += 1
            dropped.append((i, "note", name_s))
            continue
        if low_name in _SUMMARY_EXACT or name_s in _SUMMARY_EXACT:
            clean_stats["n_skip_summary_row"] += 1
            summary_rows.append({"row": row_no, "text": name_s})
            summary_at.add(i)
            continue
        # 仅标点/空白品名
        if all(not ch.isalnum() and ord(ch) < 128 for ch in name_s.replace(" ", "")):
            # allow CJK product names (non-ascii alnum check fails for CJK)
            if not any("\u4e00" <= ch <= "\u9fff" for ch in name_s):
                clean_stats["n_skip_noise_name"] += 1
                dropped.append((i, "note", name_s))
                continue

        qty_state, qty = _quantity_cell(got.get("quantity"), packs)
        # 显式 0 数量：噪声，不升成 1
        if qty_state == "zero":
            clean_stats["n_skip_zero_qty"] += 1
            dropped.append((i, "zero_quantity", name_s))
            continue
        # 写了但读不出件数：行留下、如实标记，由闸门转人工（同 weight_missing）。
        # 既无尺寸又无重量的仍按下面的全零占位行丢弃——那是噪声，不是货。
        quantity_invalid = qty_state == "invalid"

        unread: Dict[str, Tuple[str, Any]] = {}          # field -> (state, cell) of a cell that is not one usable number
        cat_raw = got.get("category") or ""
        upright = bool(_WAY_UP_RE.search(f"{name_s} {cat_raw}")) and not _PANEL_NAME_RE.search(f"{name_s} {cat_raw}")

        def dim(std: str) -> float:
            if _parse_dim_triple(got.get(std)):
                return 0.0  # "1200*400*300" 不是一个数；见下方按合并格处理
            if _parse_dim_pair(got.get(std)):
                unread[std] = ("unreadable", got.get(std))
                return 0.0  # "1500 x 4200" is two numbers, not 15,004,200: left unread, a person is asked
            state, v, factor = _measure(got.get(std), _CELL_MM)
            if state != "ok":
                if state != "missing":
                    unread[std] = (state, got.get(std))
                return 0.0
            mm = round(v * (factor or len_scale[std]), 3)
            if factor and factor != (_header_length_unit(std_to_raw[std]) or 1.0):
                convert(i, std, got.get(std), mm, "mm")
            return mm

        L, W, H = dim("length_mm"), dim("width_mm"), dim("height_mm")
        in_one_cell, face_only = False, thin_key == "length_mm"         # face_only: the "length" is the thickness that a width and a height leave over
        _stray, _own = _sizes_of(got.get("length_mm"), 3)
        if _stray and L <= 0 and W <= 0 and H <= 0:
            L, W, H = _oriented([round(x * f, 3) for x, f in zip(_stray, _own or [len_scale["length_mm"]] * 3)], ("l", "w", "h"), upright)
            in_one_cell = True
        if dims_raw_h and (L <= 0 or W <= 0 or H <= 0):
            cell = r.get(dims_raw_h)
            tri, own = dims_cells[i - 1] if i - 1 < len(dims_cells) else (None, None)
            signs = _lettered_sizes(cell)[1] or size_order
            cand = [round(x * f, 3) for x, f in zip(tri, own or [dims_scale] * 3)] if tri else []
            if own and set(own) != {1.0}:
                convert(i, "size", cell, cand[0], f"x {_plain(cand[1])} x {_plain(cand[2])} mm")
            if not tri and settled.third and _joined_sizes(cell) == 2:
                # two sizes in this cell of a column of sizes: the face, with its own thickness column
                pair, own = _sizes_of(cell, 2)
                state, v, factor = _measure(r.get(settled.third), _CELL_MM)
                if pair and state == "ok":
                    cand, signs = [round(x * f, 3) for x, f in zip(pair, own or [dims_scale] * 2)] + [round(v * (factor or third_scale), 3)], ("w", "h", "t")
            if cand:
                L, W, H = _oriented(cand, signs, upright)
                in_one_cell = True
                if not upright:
                    sizes_said.append((signs, cell, tuple(cand), (L, W, H)))
            elif cell not in (None, "") and _cell_string(cell) not in _NOTHING_WRITTEN and (dims_raw_h in colmap and colmap[dims_raw_h] == "__dims__" or _joined_sizes(cell)):
                unread["size"] = ("unreadable", cell)
        if pair_cols:
            cur = {"length_mm": L, "width_mm": W, "height_mm": H}
            for raw_h, fields in pair_cols:
                pv, own = pair_vals[raw_h][i - 1]
                if pv is None and r.get(raw_h) not in (None, "") and _cell_string(r.get(raw_h)) not in _NOTHING_WRITTEN:
                    tri, own = _sizes_of(r.get(raw_h), 3)       # "1500 x 3900 x 200" under "W x H": the third one is the thickness
                    left = [k for k in _SIZE_KEYS if k not in fields]
                    if tri and len(left) == 1 and (cur[left[0]] <= 0 or abs(cur[left[0]] - tri[2] * (own or [pair_scale[raw_h]] * 3)[2]) < 1.0):
                        fields, pv = [*fields, *left], tri
                        face_only = left == ["length_mm"]
                    else:
                        unread["size"] = ("unreadable", r.get(raw_h))
                if pv and own and set(own) != {1.0}:
                    convert(i, "size", r.get(raw_h), round(pv[0] * own[0], 3), f"x {_plain(pv[1] * own[1])} mm")
                for field, x, f in zip(fields, pv or (), own or [pair_scale[raw_h]] * 3):
                    if cur[field] <= 0:
                        cur[field] = round(x * f, 3)
            L, W, H = cur["length_mm"], cur["width_mm"], cur["height_mm"]
        dims_estimated = L <= 0 or W <= 0 or H <= 0

        def mass(std: str, scale: float) -> Tuple[Optional[float], float]:
            """(kg, what rounding in the cell can explain in kg)."""
            state, v, factor = _measure(got.get(std), _CELL_KG)
            if state != "ok":
                if state != "missing":
                    unread.setdefault("weight", (state, got.get(std)))
                return None, 0.0
            other = beside_bare[std] if factor is None else None
            if other and not dims_estimated:
                per = qty if std == "total_weight_kg" and qty else 1
                as_kg, as_other = (_implausible(L, W, H, v * f / per, thickness=thin_key) is None for f in (scale, other[0]))
                if as_kg and as_other:
                    unread.setdefault("weight", ("bare", (got.get(std), other[1])))
                    return None, 0.0
                if as_other:                    # 0.36 below "0.45 t": as kg it could be no panel
                    like_others.append((row_no, str((r.get(id_raw) if id_raw else None) or name_s), got.get(std), other[1]))
                    return v * other[0], _half_step(got.get(std)) * other[0]
            if factor is None:
                bare_read.add(std_to_raw[std])
            kg = v * (factor or scale)
            if factor and factor != (scale if _header_has_weight_unit(std_to_raw[std]) else 1.0):
                convert(i, "weight", got.get(std), kg, "kg")
            return kg, _half_step(got.get(std)) * (factor or scale)

        (unit_w, unit_half), (total_w, total_half) = mass("weight_kg", wt_scale), mass("total_weight_kg", tw_scale)
        # 件数不知道时不推另一格：单重 × ? 与 总重 ÷ ? 都是编出来的数，留 0（= 没写）
        if total_w is None and unit_w is not None and not quantity_invalid:
            total_w = unit_w * qty
        if unit_w is None and total_w is not None and not quantity_invalid:
            unit_w = total_w / qty
        if unit_w and total_w and not quantity_invalid and unit_w > 0 and total_w > 0:
            gap = abs(unit_w * qty - total_w)
            if 0.01 < gap <= unit_half * qty + total_half + 1e-9:
                # 12 x 308.3 = 3,699.6 beside 3,700: the decimals that are written explain the difference
                rounded.append((row_no, str((r.get(id_raw) if id_raw else None) or name_s), qty, unit_w, total_w))
                unit_w = total_w / qty
        unit_w = float(unit_w or 0.0)
        total_w = float(total_w or 0.0)
        # 全零占位行（无尺寸无重量）丢弃
        if L <= 0 and W <= 0 and H <= 0 and unit_w <= 0 and total_w <= 0:
            clean_stats["n_skip_zero_placeholder"] += 1
            dropped.append((i, "no_figures", name_s))
            continue

        # the sizes as the planner takes them; the questions below name them by the columns they stand in
        lying = (L, W, H)
        if (no_length or face_only) and not in_one_cell and not dims_estimated:
            wide_ones += W > max(L, H)
            lying = _oriented((W, H, L) if face_only else (W, L, H), ("w", "h", "t"), upright)
        cat = normalize_category(cat_raw) if cat_raw else _guess_category(*lying, unit_w, name_s)

        # 整行没有任何重量：不是「0 公斤」，是不知道。照 0 装箱会算出一个
        # 建立在零质量上的方案，N0 按重、载重余量与 VGM 全部失真且无告警，
        # 所以这里如实标记，由入口（MCP ingest / 上传）拦下转人工。
        weight_missing = unit_w <= 0 and total_w <= 0
        if weight_missing:
            clean_stats["n_missing_weight"] += 1

        if quantity_invalid:
            clean_stats["n_invalid_quantity"] += 1

        conf = 0.95
        if dims_estimated:
            conf -= 0.35
        if weight_missing:
            conf -= 0.2
        if quantity_invalid:
            conf -= 0.2
        conf = max(0.1, min(1.0, conf))

        # the person's own mark; without one the sheet row ("row 2"), never an invented M001 that looks like a mark.
        # Rows that come from no sheet (a JSON array) keep the counter.
        own_mark = str((r.get(id_raw) if id_raw else None) or got.get("part_no") or
                       (name_s if name_from is not None else "") or "").strip()
        mid = own_mark or (f"row {row_no}" if row_no else f"M{i:03d}")
        item = {
            "id": mid,
            "name": name_s,
            "spec": str(got.get("spec") or ""),
            "quantity": qty,
            "weight_kg": round(unit_w, 4),
            "total_weight_kg": round(total_w, 4),
            "length_mm": lying[0],
            "width_mm": lying[1],
            "height_mm": lying[2],
            "part_no": str(got.get("part_no") or ""),
            "category": cat,
            "note": str(got.get("note") or ""),
            "meta": {
                "source": source,
                "source_path": source_path,
                "column_map": dict(colmap),
                "units_in": {
                    "length_scale_to_mm": len_scale,
                    "weight_scale_to_kg": {"weight_kg": wt_scale, "total_weight_kg": tw_scale},
                },
                "confidence": round(conf, 3),
                "dims_estimated": dims_estimated,
                "weight_missing": weight_missing,
                "profile_hint": profile_hint,
            },
        }
        if quantity_invalid:
            # quantity 留 0 而不是 1：meta 被下游丢掉时，数值本身仍过不了 rows_invalid_quantity
            item["meta"]["quantity_invalid"] = True
            item["meta"]["quantity_raw"] = str(got.get("quantity"))
        found_from = len(problems)
        who = own_mark or name_s
        merged_qty = merged_at.get(("quantity", i))
        if merged_qty is not None:
            _where, _where_zh = _rows_text(merged_qty["rows"])
            if row_no != merged_qty["rows"][0]:
                problem(i, who, "quantity", merged_qty["value"], "merged_quantity", f": its quantity is in the merged cell of row {merged_qty['rows'][0]}.",
                        f"：它的数量在第 {merged_qty['rows'][0]} 行的合并单元格里。")
            else:
                problem(i, who, "quantity", merged_qty["value"], "merged_quantity",
                        f": the quantity {_cell_words(merged_qty['value'])} is in one merged cell for {_where}. Is it the total of these rows, or the "
                        "quantity of each row? Unmerge the cell and write the quantity in each row.",
                        f"：数量 {_cell_words(merged_qty['value'])} 写在一个合并单元格里（{_where_zh}）。是这几行合计，还是每行都是这个数？请取消合并，每行各写数量。")
        elif quantity_invalid:
            word = re.fullmatch(r"\s*[\d.,]+\s*([^\W\d_].*)", str(got.get("quantity")))
            problem(i, who, "quantity", got.get("quantity"), "invalid_quantity",
                    f": the quantity {_cell_words(got.get('quantity'))} is not a " + (
                        f"number of pieces: how many panels are {_cell_words(got.get('quantity'))}? Write the count." if word else "whole number of pieces. Write the count."),
                    f"：数量 {_cell_words(got.get('quantity'))} " + ("说不清是几块板，请写实际件数。" if word else "不是整数件数，请写实际件数。"))
        elif qty_state == "missing" and "quantity" in std_to_raw:
            problem(i, who, "quantity", None, "missing_quantity",
                    " has no quantity. Write the number of pieces (1 if it is one piece), or delete the row if it is not shipped.",
                    "没有数量。请写件数（只有一件就写 1）；不发货就删掉这一行。")
        if weight_missing:
            _weight_problem(problem, i, who, unread, "weight_kg" in std_to_raw or "total_weight_kg" in std_to_raw)
        merged_total = merged_at.get(("total_weight_kg", i)) if got.get("weight_kg") in (None, "") else None
        if merged_total is not None:
            _where, _where_zh = _rows_text(merged_total["rows"])
            problem(i, who, "weight", merged_total["value"], "merged_total_weight",
                    f": the total weight {_cell_words(merged_total['value'])} is in one merged cell for {_where}. Write the weight of one piece in each row.",
                    f"：总重 {_cell_words(merged_total['value'])} 写在一个合并单元格里（{_where_zh}）。请每行各写单件重量。")
        if dims_estimated:
            _size_problem(problem, i, who, {"length_mm": L, "width_mm": W, "height_mm": H}, unread, dims_raw_h, std_to_raw, r)
        else:
            strange = _implausible(L, W, H, unit_w, thickness=thin_key)
            if strange:
                code, field, value, en, zh = strange
                problem(i, who, field, _plain(value), code, ": " + en, "：" + zh)
        said_h = next((h for h, v in r.items() if isinstance(h, str) and _written(v) and colmap.get(h) not in ("quantity", "weight_kg", "total_weight_kg", *_SIZE_KEYS)
                       and _not_shipped(v, colmap.get(h) in ("id", "name", "part_no"))), None)
        counts = (f"it counts {qty:,} piece{'s' if qty != 1 else ''} of {_plain(round(unit_w, 1))} kg", f"它算了 {qty:,} 件，每件 {_plain(round(unit_w, 1))} kg")
        if said_h:
            problem(i, who, "mark", r.get(said_h), "row_not_shipped", f": the column {_cell_words(said_h)} says {_cell_words(r.get(said_h))}, and {counts[0]}. Is it packed? "
                    "If not, delete the row. If it is, delete that remark.", f"：{_cell_words(said_h)} 一列写着 {_cell_words(r.get(said_h))}，而{counts[1]}。这一行装不装？不装就删掉这一行；要装就删掉那句备注。")
        elif i in struck:
            problem(i, who, "mark", None, "row_struck_out", f" is struck through in the sheet, and {counts[0]}. Is it packed? If not, delete the row. "
                    "If it is, take the strikethrough off.",
                    f"在表里划了删除线，而{counts[1]}。这一行装不装？不装就删掉这一行；要装就去掉删除线。")
        for entry in problems[found_from:]:
            entry["item"] = len(out)
        thin, mid_side, long_side = sorted(lying)
        kept.append(_Kept(i, qty, total_w, unit_w if "weight_kg" in std_to_raw else total_w * qty,
                          long_side * mid_side / 1e6 if 0 < thin <= 0.4 * mid_side else None, thin))
        out.append(item)
        kept_rows.append(row_no)
        clean_stats["n_kept"] += 1
    clean_stats["n_skipped_total"] = int(clean_stats["n_input_rows"]) - int(
        clean_stats["n_kept"]
    )
    _LAST_CLEAN_STATS = dict(clean_stats)
    units: List[Dict[str, Any]] = [{"column": std_to_raw[s], "field": s, "to_mm": len_scale[s]}
                                   for s in ("length_mm", "width_mm", "height_mm") if s in std_to_raw]
    if dims_raw_h:
        units.append({"column": dims_raw_h, "field": "length_mm+width_mm+height_mm", "to_mm": dims_scale})
    units += [{"column": raw_h, "field": "+".join(fields), "to_mm": pair_scale[raw_h]} for raw_h, fields in pair_cols]
    units += [{"column": std_to_raw[s], "field": s, "to_kg": scale}
              for s, scale in (("weight_kg", wt_scale), ("total_weight_kg", tw_scale)) if s in std_to_raw]
    factor_of = {u["column"]: u.get("to_mm", u.get("to_kg")) for u in units}
    not_used = _judge_dropped_rows(rows, dropped, std_to_raw, dims_raw_h, out, number_of, problem, factor_of)

    # what the columns say about each other, and the list's own totals
    cargo = [rows[k.at - 1] for k in kept]
    hidden = [h for h in layout.get("hidden") or () if h]
    said, asked = _column_notes(settled, cargo, hidden)
    asked = unit_asks + asked
    differences, by_total, proved = _check_totals(rows, kept, summary_at, std_to_raw, number_of, factor_of, title,
                                                  {std_to_raw[std]: other[0] for std, other in beside_bare.items() if other})
    weight_h = std_to_raw.get("weight_kg")
    more_than_one = any(k.pieces > 1 for k in kept)
    if by_total is None and weight_h and "total_weight_kg" not in std_to_raw and not proved:
        by_total = _weights_of_rows(kept, weight_h)
    row_h = std_to_raw.get("total_weight_kg")
    if by_total is None and settled.adds_parts and row_h and not proved and not re.search(r"(?<![a-z])(?:row|line)(?![a-z])|行", _plain_header(row_h)):
        by_total = _list_problem(
            "weight", "weight_column_unclear", f"Is {_cell_words(row_h)} the weight of one panel or of all panels of the row? It is the sum of {_and_list(settled.adds_parts)}. "
            "If it is the weight of one panel, name the column 'Unit Wt (kg)'. If it is the weight of all panels of the row, name it 'Row Wt (kg)'.",
            f"{_cell_words(row_h)} 是一块板的重量，还是整行所有板的重量？它等于 {_and_list(settled.adds_parts, True)} 之和。如果是一块板的，请把表头改成“单重(kg)”；"
            "如果是整行的，请改成“整行重量(kg)”。", row_h)
    crates = _rows_are_crates([str(h or "").strip() for h in headers], colmap, cargo, kept, out, number_of)
    if crates:
        asked.append(crates)            # one piece or the whole row is no question then: it is the crate
        by_total = None
    counted_h = std_to_raw.get("quantity")
    if counted_h and not packs and not settled.product and (_count_header(counted_h) or ("",))[0] not in ("total", "per") and not any(
            s["code"] == "quantity_column_used" and s["why"][0].startswith(("it is", "with it")) for s in settled.said):
        floors_said, floors_asked = _typical_floor(sorted({*title, *(layout.get("notes") or ())}, key=lambda x: x[0] or 0), kept, [_mark_of(m) for m in out], number_of,
                                                   counted_h)
        said, asked = said + floors_said, asked + floors_asked
    parts_listed = _parts_under_panels([str(h or "").strip() for h in headers], cargo, out, kept, colmap, number_of)
    if parts_listed:
        asked.append(parts_listed)
    odd_weight = None
    if not crates and not by_total and ("quantity" in std_to_raw or not (weight_h and row_h)):          # without a quantity the two weights are asked about already
        parts_kg = next(((h, {k.at: x for k, x in zip(kept, _kilograms(cargo, h)) if x}) for h in settled.weighed_parts), None)
        odd_weight, by_total = _weights_tested(kept, out, weight_h, row_h, parts_kg, number_of, {p["item"] for p in problems})
        if proved:
            by_total = None                 # the list's own total shows which reading is meant
    if by_total is None and settled.open_total and not proved and not crates and more_than_one:
        name, k = _cell_words(settled.open_total), next(k for k in kept if k.pieces > 1)
        where, where_zh = _label(number_of(k.at), _mark_of(out[kept.index(k)]))
        by_total = {**_list_problem(
            "weight", "weight_column_unclear", f"{where}: is {name} {_plain(round(k.kg, 1))} kg the weight of one panel, or of all {k.pieces:,} panels of the row? If it is the weight of one "
            "panel, name the column 'Unit Wt (kg)'. If it is the weight of all of them, name it 'Row Wt (kg)'.",
            f"{where_zh}：{name} 的 {_plain(round(k.kg, 1))} kg 是一块板的重量，还是这一行 {k.pieces:,} 块板的？如果是一块板的，请把表头改成“单重(kg)”；如果是整行的，请改成“整行重量(kg)”。",
            settled.open_total), "row": number_of(k.at)}
    if by_total:
        asked.append(by_total)
    elif weight_h and not crates and "total_weight_kg" not in std_to_raw and not proved and more_than_one and not _weight_says(weight_h) and not any(
            s["code"] == "weight_column_used" for s in settled.said):
        said.append(_assumption("weight_of_one_piece", [], f"The column {_cell_words(weight_h)} is taken as the weight of one piece, not of the whole row.",
                                f"{_cell_words(weight_h)} 一列按单件重量读，不是整行的重量。"))
    nameless = [u["column"] for u in units if "to_mm" in u and u["to_mm"] == 1.0 and not _header_has_length_unit(u["column"])]
    longest = [max(m[k] for k in _SIZE_KEYS) for m in out if min(m[k] for k in _SIZE_KEYS) > 0]
    if nameless and not conversions and "to_mm" not in stated and longest and max(longest) < 700.0 and min(longest) >= 100.0 and any(
            _PANEL_NAME_RE.search(str(text)) for text in (*headers, *(m["name"] for m in out))):
        # 150 x 390 x 20 with 0.45: centimetres and tonnes make a small panel of 0.45 kg that no other check would doubt
        largest = max(out, key=lambda m: m["length_mm"])
        shown = " x ".join(_plain(largest[k]) for k in _SIZE_KEYS)
        asked.append(_list_problem(
            "size", "size_unit_unclear", f"In which unit are the sizes? {_and_list(nameless)} name{'s' if len(nameless) == 1 else ''} none, and in mm the largest panel is only {shown} mm. "
            "Write the unit in the header, for example 'Width (cm)' or 'Width (mm)'.",
            f"尺寸用的是什么单位？{_and_list(nameless, True)} 没有写单位，按 mm 读，最大的板只有 {shown} mm。请在表头写明单位，例如“宽(cm)”或“宽(mm)”。", ", ".join(nameless)))
    missing = [m for m in _missing_columns(headers, colmap, rows, name_from, out, cargo, [rows[i - 1] for i in summary_at], dims_raw_h)
               if not (unit_asks and m["field"] == "quantity")]
    if "quantity" not in std_to_raw and weight_h and row_h and not any(m["field"] == "quantity" for m in missing):
        times = [(k, float(m["total_weight_kg"]) / float(m["weight_kg"])) for k, m in zip(kept, out) if m["weight_kg"] and m["total_weight_kg"]]
        if any(not 0.98 < x < 1.02 for _k, x in times):
            whole = all(abs(x - round(x)) <= 0.01 * x for _k, x in times)
            shown = [(_label(number_of(k.at), _mark_of(out[kept.index(k)])), f"{x:.4g}") for k, x in times[:3]]
            missing.append(_list_problem(
                "quantity", "quantity_column_unclear", f"The list has no quantity column. Add a column 'Qty' with the number of pieces of each row. {_cell_words(row_h)} divided by {_cell_words(weight_h)} gives "
                + ", ".join(f"{x}{' pieces' if whole else ''} in {en[:1].lower() + en[1:]}" for (en, _zh), x in shown) + (" ..." if len(times) > 3 else "") + ".",
                f"没有数量列，请加上：加一列“数量”，写每行的件数。{_cell_words(row_h)} 除以 {_cell_words(weight_h)}，" + "，".join(f"{zh}是 {x}{' 件' if whole else ''}" for (_en, zh), x in shown)
                + (" ……" if len(times) > 3 else "") + "。", row_h))
    problems += layout.get("asked") or ()
    reading = _reading_record(headers, colmap, rows, out, problems=problems, whole=missing + asked, units=units, name_from=name_from,
            also_read=(*units_read, *(settled.product or ()), settled.third, dims_raw_h),
                              summary_rows=summary_rows, rows_not_used=not_used, kept_rows=kept_rows if row_numbers is not None else None)
    notes: List[Dict[str, Any]] = list(layout.get("said") or ())
    pieces_at = {k.at: k.pieces for k in kept}
    side = [(columns, sum(n for at, n in pieces_at.items() if first <= at <= last)) for columns, first, last in layout.get("side_by_side") or ()]
    if side:
        notes.append(_assumption("lists_side_by_side", [], f"{len(side)} lists stand side by side and were all read: "
                                 + _and_list_of([f"columns {columns} ({n:,} pieces)" for columns, n in side]) + ".",
                                 f"表里并排放着 {len(side)} 份清单，都读了：" + "、".join(f"{columns.replace(' to ', '-')} 列（{n:,} 件）" for columns, n in side) + "。"))
    hidden_at = [at for at in sorted(layout.get("hidden_rows") or ()) if at in pieces_at]
    if hidden_at:
        where, where_zh = _rows_text([number_of(at) for at in hidden_at])
        n, many = sum(pieces_at[at] for at in hidden_at), len(hidden_at) > 1
        notes.append(_assumption("hidden_rows_counted", [number_of(at) for at in hidden_at], f"{where[:1].upper() + where[1:]} {'are' if many else 'is'} hidden in the sheet and "
                                 f"{'are' if many else 'is'} counted, {n:,} piece{'s' if n != 1 else ''}.",
                                 f"{where_zh}在工作表里是隐藏的，已计入，共 {n:,} 件。"))
    unseen = [h for h in hidden if (h in colmap or h == dims_raw_h) and not any(h in item["columns"] for item in settled.asked)]
    if unseen:
        notes.append(_assumption("hidden_columns_read", [], f"The column{'s' if len(unseen) > 1 else ''} {_and_list(unseen)} {'are' if len(unseen) > 1 else 'is'} hidden in the sheet "
                                 f"and {'were' if len(unseen) > 1 else 'was'} read.", f"{_and_list(unseen, True)} 列在工作表里是隐藏的，已读取。"))
    if out and "quantity" not in std_to_raw and not any(p["code"] == "quantity_column_unclear" for p in missing + asked):
        n = len(out)
        notes.append(_assumption("quantity_column_missing", [], f"No quantity column was found: each row is counted as 1 piece ({n} row{'s' if n != 1 else ''} = "
                                 f"{n} piece{'s' if n != 1 else ''}).", f"没有找到数量列：每行按 1 件算（{n} 行 = {n} 件）。"))
    notes += said
    if swapped:
        high, thick = (_cell_words(x) for x in swapped)
        notes.append(_assumption("height_used_as_length", [], f"The list has no length column: {high} is taken as the length and {thick} as the thickness"
                                 + ("; where a panel is wider than high, its width is the length." if wide_ones else "."),
                                 f"清单没有“长”这一列：把 {high} 当作长，{thick} 当作厚" + ("；宽比高大的板，把宽当作长。" if wide_ones else "。")))
    if sizes_said and dims_raw_h:
        notes += _size_note(dims_raw_h, *sizes_said[0])
    notes += _unit_notes(cargo, units, conversions, stated, by_title, bare_read) + comma_notes
    if like_others:
        row, mark, cell, other_cell = like_others[0]
        where, where_zh = _label(row, mark)
        more = (f" ({len(like_others)} rows)", f"（共 {len(like_others)} 行）") if len(like_others) > 1 else ("", "")
        notes.append(_assumption("unit_of_other_cells", [x[0] for x in like_others], f"{where}: the weight {_cell_words(cell)} names no unit and is read like {_cell_words(other_cell)}, "
                                 f"because {_cell_words(cell)} kg could be no panel of this size{more[0]}.",
                                 f"{where_zh}：重量 {_cell_words(cell)} 没有写单位，按 {_cell_words(other_cell)} 的单位读，因为按 kg 算不可能是这么大的板{more[1]}。"))
    if rounded:
        row, mark, pieces, one, total = rounded[0]
        where, where_zh = _label(row, mark)
        many = f" ({len(rounded)} rows)" if len(rounded) > 1 else ""
        notes.append(_assumption("weights_rounded", [x[0] for x in rounded], f"{where}: {pieces:,} x {_plain(one)} kg = {_plain(one * pieces)} kg, and the total weight is "
                                 f"{_plain(total)} kg. Rounding explains the difference, so the total weight is used{many}.",
                                 f"{where_zh}：{pieces:,} × {_plain(one)} kg = {_plain(one * pieces)} kg，总重写的是 {_plain(total)} kg。差的是四舍五入，按总重算"
                                 + (f"（共 {len(rounded)} 行）" if len(rounded) > 1 else "") + "。"))
    reading["assumptions"] = notes + differences + ([odd_weight] if odd_weight else [])
    basis = [_weight_kind(h) for h in (row_h, weight_h) if h]
    if basis and (basis[0] > 1 or basis[0] < -1):
        reading["weight_basis"] = "gross" if basis[0] > 0 else "net"          # what the header of the column that was used says
    # every piece written in the file, counted from the cells and not from the rows that were kept: the conservation
    # check of the plan is held to this number as well
    left_out, pieces_written = {i for i, _why, _text in dropped}, 0
    for i, r in enumerate(_checked(rows), 1):
        state, count = _quantity_cell(r.get(std_to_raw["quantity"]), packs) if "quantity" in std_to_raw else ("missing", 1)
        if i not in summary_at and (i not in left_out or state == "ok"):
            pieces_written += count
    reading["pieces_on_list"] = pieces_written
    _LAST_READING = reading
    return out


def _size_note(column: str, signs: Sequence[str], cell: Any, written: Sequence[float], lying: Tuple[float, float, float]) -> List[Dict[str, Any]]:
    """How the first cell with all sizes was read, when the header does not name length, width and height: what is the
    width and what is the height of "1500×3600×180" is said by the header (宽×高×厚) or by the usual order of a panel."""
    given = dict(zip(signs, written))
    name = _cell_words(column)
    if "l" in given:
        if given["l"] == lying[0]:
            return []
    elif given or written[0] < written[1] and written[2] <= min(written[:2]):
        w, h, t = (given[s] for s in ("w", "h", "t")) if given else written
        return [_assumption("size_order", [], f"In the column {name}, {_cell_words(cell)} is read as {w:.10g} wide, {h:.10g} high, {t:.10g} thick (mm).",
                            f"{name} 一列里的 {_cell_words(cell)} 读作宽 {w:.10g}、高 {h:.10g}、厚 {t:.10g}（mm）。")]
    return [_assumption("size_order", [], f"In the column {name} the longest side is taken as the length: {_cell_words(cell)} is {lying[0]:.10g} mm long.",
                        f"{name} 一列里最长的一边当作长：{_cell_words(cell)} 的长是 {lying[0]:.10g} mm。")]


# a number with thousands separators only in threes ("1,500"); "1,5" is not read
_PAIR_NUM = r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_DIM_PAIR_RE = re.compile(
    r"^\s*" + _PAIR_NUM + r"\s*" + _CELL_UNIT + r"?\s*[x×*✕]\s*" + _PAIR_NUM + r"\s*" + _CELL_UNIT + r"?\s*$", re.I
)


def _parse_dim_pair(v: Any) -> Optional[Tuple[float, float]]:
    """"1500 x 4200" / "1,500 x 4,200" -> (1500, 4200). A triple is not a pair (the triple reader handles it)."""
    if v is None or isinstance(v, (int, float)) or len(str(v)) > _LONG_TEXT:
        return None
    m = _DIM_PAIR_RE.match(str(v))
    if not m:
        return None
    return float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))


def _guess_category(L: float, W: float, H: float, weight: float, name: str) -> str:
    n = name.lower()
    if any(k in name or k in n for k in ("玻璃", "fragile", "易碎")):
        return "fragile"
    if any(k in name or k in n for k in ("吨袋", "集装袋", "bulk")):
        return "bulk_bag"
    if any(k in name or k in n for k in ("托盘", "pallet")):
        return "pallet"
    if any(k in name or k in n for k in ("纸箱", "carton")):
        return "carton"
    if L >= 4000:
        return "long_item"
    if max(L, W, H) <= 800 and weight <= 50:
        return "carton"
    return "generic"


#: header detection looks this far down the sheet, and further only when no row up to here is a header (see _choose_header_row)
HEADER_SCAN_ROWS, HEADER_SCAN_LIMIT = 15, 100
_NAMING_FIELDS = {"id", "name", "part_no", "category", "spec"}


def _header_cells(cells: Sequence[Any]) -> Dict[int, str]:
    """{column: field} of the cells of a row that read as column names, each field once. The size of the glass counts as
    well: it is a header, although it does not give the size of the panel."""
    out: Dict[int, str] = {}
    for j, c in enumerate(cells or ()):
        if c is None or not isinstance(c, str) or not c.strip() or _is_number_cell(c):
            continue
        raw = c.strip()
        field = _field_of(raw)
        std = field[0] if field else "quantity" if _count_header(raw) and not _is_statement(raw) else None
        if std and std not in out.values():
            out[j] = std
    return out


def _required_groups(cells: Sequence[Any]) -> set:
    """Which of name / quantity / weight / length / width / height a candidate header row maps."""
    groups: set = set()
    for std in build_column_map([str(c or "").strip() for c in cells]).values():
        if std in ("name", "quantity", "length_mm", "width_mm", "height_mm"):
            groups.add(std)
        elif std in ("weight_kg", "total_weight_kg"):
            groups.add("weight")
        elif std == "__dims__":
            groups.update(("length_mm", "width_mm", "height_mm"))
        elif std.startswith(PAIR_PREFIX):
            groups.update(std[len(PAIR_PREFIX):].split(":"))
    return groups


def _gives_figures(fields: Iterable[str]) -> bool:
    return any(std == "quantity" or _is_measure(std) for std in fields)


def _is_figure(v: Any) -> bool:
    """A cell of the table itself: a number, a number with its unit, or sizes joined by x."""
    return _is_number_cell(v) or isinstance(v, str) and (_measure(v, _CELL_KG)[0] == "ok" or _measure(v, _CELL_MM)[0] == "ok" or _joined_sizes(v) > 1
                                                          or _quantity_cell(v)[0] == "ok")


def _choose_header_row(data: Sequence[Sequence[Any]]) -> int:
    """Index of the header row: of the first 15 rows the one in which the most cells name a field, at least two and one of
    them a figure, the earliest on a tie. The search ends at the first row with figures under such a header, so a header
    in row 1 stays the header whatever comes further down; only a box of sums above the list ("Project | Total Qty" over
    "Tower X | 12"), which names no pieces, does not end it. One cell is never enough: "Panel schedule (all dimensions in
    mm)" holds the word for a size, was taken as the header, and the list under it was refused with a wrong question."""
    found, columns = None, {}
    for idx, row in enumerate(data[:HEADER_SCAN_LIMIT]):
        if idx >= HEADER_SCAN_ROWS and found is not None:
            break
        if not row:
            continue
        if _NAMING_FIELDS & set(columns.values()) and any(
                j < len(row) and _is_figure(row[j]) for j, std in columns.items() if std == "quantity" or _is_measure(std)):
            break
        cells = _header_cells(row)
        if len(cells) > max(1, len(columns)) and _gives_figures(cells.values()):
            found, columns = idx, cells
    return found or 0


def _is_number_cell(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    try:
        float(str(v).strip().replace(",", ""))
        return True
    except ValueError:
        return False


def _is_empty(v: Any) -> bool:
    return v is None or isinstance(v, str) and not v.strip()


def _compose_header(parent: str, child: str) -> str:
    """One label from a two-row header: "Dimensions (mm)" over "L" -> "L (mm)"; "Weight (kg)" over "Total" ->
    "Weight (kg) Total". The first spelling that maps to a field wins; otherwise the child's own text. What the group
    says about whose figure it is stays in the label: "Glass" over "Width" is "Glass Width", "Net weight" over "Unit" is
    no gross weight, and "L5" over "Qty" are the pieces of one level."""
    if not child:
        return parent
    if not parent:
        return child
    unit = re.search(r"\([^)]*\)|\[[^\]]*\]", parent)
    bare = re.sub(r"\s*(?:\([^)]*\)|\[[^\]]*\])", "", parent).strip()
    with_unit = f" {unit.group(0)}" if unit and not re.search(r"[(\[]", child) else ""
    if _owner(parent) in ("part", "pack"):
        return f"{bare} {child}{with_unit}"
    kind = _count_header(child)
    if kind and kind[0] == "plain" and ((_count_header(f"{bare} {child}") or ("plain",))[0] != "plain"):
        return f"{bare} {child}"
    if all((_field_of(text) or ("",))[0] in ("weight_kg", "total_weight_kg") for text in (parent, f"{parent} {child}")):
        return f"{parent} {child}"
    group_of_dims = (_field_of(parent) or ("",))[0] == "__dims__"
    if group_of_dims and child.strip(". ").lower() in ("d", "t"):
        child = "Depth"  # "D" / "T" under "Dimensions" is the depth / thickness, not a diameter
    cands = []
    if with_unit:
        cands.append(f"{child}{with_unit}")
    cands.append(child)
    if not group_of_dims:  # under a group of dimensions one column is one dimension, never all three
        cands.append(f"{parent} {child}")
    for cand in cands:
        if _field_of(cand) or _count_header(cand):
            return cand
    return child


def _two_row_header(ranges: Optional[Sequence[Tuple[int, int, int, int]]], data: Sequence[Sequence[Any]], h: int) -> Optional[List[str]]:
    """A header in two rows: a group label ("Dimensions (mm)") over L / W / D, and single labels beside it. The merged cells
    of a sheet say how far a group reaches. Where none are known (a CSV file, or a label typed over the first column of its
    group only) it reaches over the blank header cells after it that have a label under them, and it is taken only when
    more columns are read that way. None when the row below is no sub-header (a number in it, fewer than two labels)."""
    if h < 0 or h + 1 >= len(data) or not data[h] or not data[h + 1]:
        return None
    head, sub = list(data[h]), list(data[h + 1])
    width = max(len(head), len(sub))
    head += [None] * (width - len(head))
    sub += [None] * (width - len(sub))
    labels = [c for c in sub if not _is_empty(c)]
    if len(labels) < 2 or any(_is_figure(c) for c in labels):
        return None
    if not any(_is_empty(head[j]) and not _is_empty(sub[j]) for j in range(width)):
        return None
    parent = ["" if _is_empty(c) else str(c).strip() for c in head]
    merged = False
    for min_col, min_row, max_col, max_row in ranges or ():
        if min_row <= h + 1 <= max_row and max_col > min_col:
            label = parent[min_col - 1] if min_col - 1 < width else ""
            for col in range(min_col, min(max_col, width) + 1):
                parent[col - 1] = label
            merged = True
        elif min_row == h + 1 and max_row >= h + 2:
            merged = True
    child = ["" if _is_empty(c) else str(c).strip() for c in sub]

    def together() -> List[str]:
        labels = [_compose_header(p, c) for p, c in zip(parent, child)]
        # "LH | RH" over "Qty | Qty": two columns that differ only in their group keep its words
        return [f"{p} {c}" if c and p and any(x == label and parent[k] != p for k, x in enumerate(labels) if k != j) and (
            _field_of(f"{p} {c}") or _count_header(f"{p} {c}")) else label for j, (label, p, c) in enumerate(zip(labels, parent, child))]

    if merged:
        return together()
    group = ""
    for j in range(width):
        if parent[j]:
            group = parent[j] if child[j] else ""
        elif child[j]:
            parent[j] = group
        else:
            group = ""
    composed = together()
    return composed if len(_header_cells(composed)) > len(_header_cells(head)) else None


def _stacked_header(head: Sequence[str], below: Sequence[Any]) -> Optional[List[str]]:
    """Header words that go on in the next row: "Panel" over "Mark", "Qty" over "(nos)", "Weight per" over "piece (kg)".
    Taken only when every cell of that row stands under a header and more columns, or more units, are read that way."""
    sub = ["" if _is_empty(c) else str(c).strip() for c in below or ()]
    written = [c for c in sub if c]
    if len(written) < 2 and not (written and re.match(r"[(\[（【]", written[0])) or any(c and (j >= len(head) or not head[j] or _is_figure(c)) for j, c in enumerate(sub)):
        return None
    head = [re.sub(r"(?<=\S)\s+in$", "", text, flags=re.I) if j < len(sub) and sub[j] else text for j, text in enumerate(head)]
    joined = [f"{text} {sub[j]}".strip() if j < len(sub) else text for j, text in enumerate(head)]

    def worth(labels: Sequence[str]) -> Tuple[int, int]:
        return len(_header_cells(labels)), sum(1 for text in labels if text and (_header_length_unit(text) or _header_weight_unit(text)))

    return joined if worth(joined) > worth(head) else None


def _twin_header(head: Sequence[Any], below: Sequence[Any]) -> Optional[List[str]]:
    """The header twice, in English and in Chinese: "Panel Mark | Qty | Width (mm)" over 板块编号 | 数量 | 宽(mm). It is one header,
    "板块编号 Panel Mark", as when both words stand in one cell. The Chinese words go first, whichever row they stand in."""
    rows = [["" if _is_empty(c) else str(c).strip() for c in row or ()] for row in (head, below)]
    width = max(map(len, rows))
    top, sub = (row + [""] * (width - len(row)) for row in rows)
    both = [j for j in range(width) if top[j] and sub[j]]
    if len(both) < 3 or len(both) < 0.8 * max(sum(map(bool, top)), sum(map(bool, sub))) or any(_is_figure(c) for c in sub if c):
        return None
    chinese = [sum(1 for j in both if re.search(r"[\u4e00-\u9fff]", row[j])) / len(both) for row in (top, sub)]
    if sorted(chinese)[0] > 0.2 or sorted(chinese)[1] < 0.6 or min(len(_header_cells(top)), len(_header_cells(sub))) < 2:
        return None
    first, second = (top, sub) if chinese[0] > chinese[1] else (sub, top)
    return [f"{a} {b}".strip() for a, b in zip(first, second)]


#: what may stand in a row of units; the label of the row ("Units", 单位) and the unit of a column that is not read as well
_IN_UNIT_ROW_RE = re.compile(rf"[(\[【]?(?:{_UNIT_WORD}|{_COUNT_UNIT_WORD}|m2|m3|sq\.?\s*m|sqm|cbm|kn|kg/(?:m2|sqm|m|pcs?|ea|件|块)|t/(?:pcs?|件|块)|平方米|units?|uom|单位|ref\.?|-|—|\"|')\.?[)\]】]?", re.I)


def _unit_row(row: Sequence[Any], headers: Sequence[str]) -> Optional[Dict[int, str]]:
    """{column: unit} when the row under the header gives units ("mm", "mm", "kg"), at least one of them a unit of a size or
    a weight that the header asks for. One unit alone ("[lb]" under "Unit Wt") only where the header names none."""
    cells = {j: _cell_string(c) for j, c in enumerate(row or ()) if not _is_empty(c)}
    if not cells or not all(_IN_UNIT_ROW_RE.fullmatch(c) for c in cells.values()):
        return None
    units = {j: _bare_unit(c) or c for j, c in cells.items()}
    measured = [j for j, u in units.items() if (re.fullmatch(_UNIT_WORD, u) or u in ('"', "'")) and j < len(headers) and _is_measure((_field_of(headers[j]) or ("",))[0])]
    if len(cells) < 2 and any(_header_weight_unit(headers[j]) or _header_length_unit(headers[j]) for j in measured):
        return None
    return units if measured else None


def _with_units(headers: Sequence[str], units: Dict[int, str]) -> List[str]:
    """The unit of the row under the header belongs to the header: "W" over "mm" -> "W (mm)", "No." over "pcs" -> "No. (pcs)".
    One "cm" for "Width | Height | Depth", often in a merged cell, is the unit of all three."""
    out = []
    lengths = {u for u in units.values() if u in _CELL_MM}
    for j, text in enumerate(headers):
        unit = units.get(j, "")
        if not unit and len(lengths) == 1 and text and (_field_of(text) or ("",))[0] in _SIZE_FIELDS and _owner(text) not in ("part", "pack"):
            unit = next(iter(lengths))
        if re.fullmatch(_UNIT_WORD, unit):
            text = re.sub(r"(?<=\S)\s+in$", "", text, flags=re.I)              # "Weight in" over "t"
        std = (_field_of(text) or ("",))[0] if text else ""
        named = [_header_weight_unit(text)] if "weight" in std else [_header_length_unit(text)] if std and _is_measure(std) else [_header_weight_unit(text), _header_length_unit(text)]
        if text and re.fullmatch(rf"{_UNIT_WORD}|[\"']", unit) and not any(named):
            text = f"{text} ({unit})"
        elif text and re.fullmatch(r"pcs?|nos|ea|件|块|樘|套|片|个", unit) and not (_count_header(text) or ("", False))[1] and (
                not _field_of(f"{text} (kg)") or _BARE_TOTAL_RE.fullmatch(_plain_header(text))):
            text = f"{text} ({unit})"
        elif text and unit in ("no", "ref") and not std and (_field_of(f"{text} {unit}") or ("",))[0] == "id":
            text = f"{text} {unit}"                 # "Unit" over "No."
        out.append(text)
    return out


def _read_header(data: Sequence[Sequence[Any]], h: int, ranges: Optional[Sequence[Tuple[int, int, int, int]]]) -> Tuple[List[str], int, int]:
    """(one label per column, index of the first header row, index of the first row under the header): one row or two, and
    the row of units under them. The same for a sheet and for a CSV file, and for a second header further down."""
    labels = ["" if _is_empty(c) else str(c).strip() for c in data[h]]
    top, start = h, h + 1

    def units_at(k: int) -> Optional[Dict[int, str]]:
        return _unit_row(data[k], labels) if k < len(data) else None

    twin = _twin_header(data[h], data[start]) if start < len(data) and not units_at(start) else None
    twin_above = _twin_header(data[h - 1], data[h]) if h and not twin else None
    if twin:
        labels, start = twin, start + 1
    elif twin_above:
        labels, top = twin_above, h - 1
    elif not units_at(start):
        below = _two_row_header(ranges, data, h)
        if below:
            labels, start = below, h + 2
        elif h and data[h - 1] and sum(1 for c in data[h - 1] if not _is_empty(c)) > 1 and not any(
                _is_figure(c) or _is_statement(c) for c in data[h - 1] if not _is_empty(c)):
            # the sub-header names more columns than the groups over it: "Item | Size | Weight" over "Mark | Qty | W | H | D | Unit | Total"
            above = _two_row_header(ranges, data, h - 1) or _stacked_header(["" if _is_empty(c) else str(c).strip() for c in data[h - 1]], data[h])
            if above and len(_header_cells(above)) > len(_header_cells(labels)):
                labels, top = above, h - 1
        if start == h + 1 and top == h and start < len(data):
            stacked = _stacked_header(labels, data[start])
            if stacked:
                labels, start = stacked, start + 1
    if start < len(data) and not any(not _is_empty(c) for c in data[start] or ()) and units_at(start + 1):
        start += 1
    units = units_at(start)
    if units:
        labels, start = _with_units(labels, units), start + 1
    return labels, top, start


def _checked(data: Iterable[Any]) -> Iterable[Any]:
    """The rows, with the stop check of a timed-out run every 1,024 of them: a sheet with one cell in the last row of
    Excel has a million."""
    from packing_assistant.runtime.cancel import check as cancel_check

    for n, row in enumerate(data):
        if not n % 1024:
            cancel_check()
        yield row


def _column_letter(j: int) -> str:
    text, n = "", j + 1
    while n:
        n, rest = divmod(n - 1, 26)
        text = chr(65 + rest) + text
    return text


def _named_columns(headers: Sequence[str], data: Sequence[Sequence[Any]], columns: Optional[Tuple[int, int]] = None) -> List[str]:
    """A column that holds data under an empty header, or under a header another column has already, gets a name that
    says where it is. Both were lost without a word: the rows are dicts, and the last column of a name won.
    ``columns``: the part of the sheet [first, last) that is looked at."""
    first, last = columns or (0, 1 << 30)
    used: set = set()
    for r in _checked(data):
        if r:
            used.update(j for j, c in enumerate(r) if first <= j < last and c not in (None, "") and (not isinstance(c, str) or c.strip()))
    width = max([len(headers), *(j + 1 for j in used)], default=0)
    out: List[str] = []
    seen: set = set()
    for j in range(width):
        text = headers[j] if j < len(headers) else ""
        if text and text not in seen:
            seen.add(text)
            out.append(text)
        elif j in used:
            out.append(f"{text} (column {_column_letter(j)})" if text else f"column {_column_letter(j)}, no header")
        else:
            out.append("")
    return out


class _Part:
    """A table of the sheet: the names of its columns (empty outside of ``columns``), its header rows and its data rows."""

    def __init__(self, labels: List[str], columns: Tuple[int, int], top: int, start: int, end: int) -> None:
        self.labels, self.columns, self.top, self.start, self.end = labels, columns, top, start, end
        self.repeated: List[int] = []       # rows that say the header again
        self.names: List[str] = []


def _side_by_side(labels: Sequence[str]) -> List[Tuple[int, int]]:
    """Columns [first, last) of the lists that stand next to each other under one header row: a mark column comes again, and
    at least two of its figures (quantity, weight, sizes) stand on both sides of it."""
    fields = [(_field_of(text) or ("",))[0] if text else "" for text in labels]
    figures = [std if std == "quantity" or std and _is_measure(std) and _owner(labels[j]) not in ("part", "pack") else "" for j, std in enumerate(fields)]
    cuts = [0]
    for j, std in enumerate(fields):
        if std not in ("id", "name", "part_no"):
            continue
        before, after = set(figures[cuts[-1]:j]) - {""}, set(figures[j:]) - {""}
        if len(before) > 1 and len(before & after) > 1:
            cuts.append(j)
    return list(zip(cuts, [*cuts[1:], len(labels)]))


def _same_words(row: Sequence[Any], header: Sequence[Any], columns: Tuple[int, int]) -> bool:
    """Every cell of the row is the header's own: the header printed again on the next page."""
    cells = [(j, c) for j, c in enumerate(row[:columns[1]]) if j >= columns[0] and not _is_empty(c)]
    return len(cells) > 1 and all(j < len(header) and isinstance(c, str) and _norm_header(c) == _norm_header(header[j]) for j, c in cells)


def _parts_of(data: Sequence[Any], labels: List[str], columns: Tuple[int, int], top: int, start: int,
              ranges: Optional[Sequence[Tuple[int, int, int, int]]]) -> List[_Part]:
    """The tables that stand under each other in these columns. A row that names columns as a header does, and is not the
    header in use, begins a new one: its rows were read with the columns of the first ("1500" under Width became 1,500
    pieces)."""
    first, last = columns
    part = _Part(labels, columns, top, start, len(data))
    parts, header_rows = [part], list(data[top:start])
    k = start
    for k_now, row in enumerate(_checked(data)):
        if k_now < k or not row:
            continue
        cells = row[first:last]
        texts = [c for c in cells if not _is_empty(c)]
        if len(texts) < 2 or any(not isinstance(c, str) or _is_figure(c) for c in texts):
            continue
        if any(_same_words(row, header, columns) for header in header_rows if header):
            part.repeated.append(k_now)
            continue
        fields = _header_cells(cells)
        if len(fields) < 2 or not _gives_figures(fields.values()) or not (len(fields) > 2 or _NAMING_FIELDS & set(fields.values())):
            continue
        own = [[None if not first <= j < last else c for j, c in enumerate(r)] if r else r for r in data[k_now:k_now + 4]]
        found, _top, begins = _read_header(own, 0, [(a, b - k_now, c, d - k_now) for a, b, c, d in ranges or () if b > k_now] if ranges is not None else None)
        part.end = k_now
        part = _Part(found, columns, k_now, k_now + begins, len(data))
        parts.append(part)
        header_rows, k = list(data[k_now:part.start]), part.start
    return parts


def _columns_alike(base: Sequence[str], other: Sequence[str]) -> Optional[Dict[str, str]]:
    """header of the second table -> header of the first one that gives the same thing, when both give the same figures in
    the same units, so that the rows can stand under one header; None when a person has to look."""
    mine, theirs = ({std: h for h, std in build_column_map(names).items()} for names in (base, other))
    named = ("id", "name", "part_no", "category", "spec")

    def figures(columns: Dict[str, str]) -> Dict[str, Tuple[Any, ...]]:
        out: Dict[str, Tuple[Any, ...]] = {}
        for std, h in columns.items():
            if std in ("weight_kg", "total_weight_kg"):
                out[std] = (_header_weight_unit(h), _weight_says(h), _weight_kind(h))
            elif _is_measure(std):
                out[std] = (_header_length_unit(h), _size_signs(h))
            elif std == "quantity":
                out[std] = (_count_header(h) or ("plain",))[:1]
        return out

    if figures(mine) != figures(theirs) or not figures(mine) or not any(k in mine for k in named) or not any(k in theirs for k in named):
        return None
    same = {h: h for h in other if h and h in base}
    for std, h in theirs.items():
        if h not in same and std in mine and mine[std] not in same:
            same[h] = mine[std]
    return same if all(h in same.values() for std, h in mine.items() if std == "quantity" or _is_measure(std)) else None


def _read_sheet(data: List[Any], *, source: str, source_path: str, ranges: Optional[Sequence[Tuple[int, int, int, int]]] = None,
                hidden_rows: Iterable[int] = (), hidden_columns: Iterable[int] = (), struck_rows: Iterable[int] = ()) -> List[Dict[str, Any]]:
    """The rows of a sheet, or of a CSV file, as rows_to_ir takes them: where the header is, which tables there are, what is
    merged or hidden. ``ranges``: the merged cells, None when the file does not say (CSV)."""
    if not data:
        out = rows_to_ir([], headers=[], source=source, source_path=source_path, row_numbers=[])
        _LAST_READING.update({"header_row": 1, "header_detected": False, "header_rows": [1]})
        return out
    labels, top, start = _read_header(data, _choose_header_row(data), ranges)
    labels += [""] * (max((len(r) for r in data[top:start] if r), default=0) - len(labels))
    said: List[Dict[str, Any]] = []
    asked: List[Dict[str, Any]] = []
    blocks = _side_by_side(labels)
    parts = [part for columns in blocks for part in _parts_of(
        data, [text if columns[0] <= j < columns[1] else "" for j, text in enumerate(labels)], columns if len(blocks) > 1 else (0, 1 << 30), top, start, ranges)]
    first = parts[0]
    names: List[str] = []
    rows: List[Dict[str, Any]] = []
    numbers: List[int] = []
    repeated: List[int] = []
    merged: List[Dict[str, Any]] = []
    other_types: List[Dict[str, Any]] = []
    side: List[Tuple[str, int, int]] = []
    header_rows = list(range(top + 1, start + 1))
    for part in parts:
        part.names = _named_columns(part.labels, data[part.start:part.end], part.columns)
        same: Optional[Dict[str, str]] = {h: h for h in part.names if h} if part is first else _columns_alike(first.names, part.names)
        letters = tuple(_column_letter(j) for j in (part.columns[0], max((j for j, text in enumerate(part.labels) if text), default=0)))
        if same is None:
            if part.top == top:
                asked.append({"row": top + 1, "mark": "", "field": "list", "value": None, "code": "lists_side_by_side", "item": None,
                              "text": f"Row {top + 1} holds the headers of two lists side by side, and the columns {letters[0]} to {letters[1]} differ from the first list. "
                                      "They were not read. Put one list under the other with the same columns, or save each as a file of its own.",
                              "text_zh": f"第 {top + 1} 行并排放着两份清单的表头，{letters[0]}-{letters[1]} 列和第一份不一样，没有读。请把两份上下放、用同样的列，或各存一个文件。"})
            else:
                row = part.top + 1
                asked.append({"row": row, "mark": "", "field": "list", "value": None, "code": "second_table", "item": None,
                              "text": f"Row {row} is a header again, with other columns than row {top + 1} ({_and_list([h for h in part.labels if h][:8])}). The rows under it were "
                                      "not read. Put all panels under one header, or delete the second table when it only sums up the first.",
                              "text_zh": f"第 {row} 行又是一行表头，和第 {top + 1} 行的列不一样（{_and_list([h for h in part.labels if h][:8], True)}），它下面的行没有读。"
                                         "请把板块放到同一个表头下；如果第二张表只是汇总，请删掉它。"})
            continue
        if part is not first and part.top != top:
            header_rows.append(part.top + 1)
            if [same.get(h, h) for h in part.names] != first.names[:len(part.names)] and any(data[part.start:part.end]):
                said.append(_assumption("second_table_read", [part.top + 1], f"Row {part.top + 1} is a header again, with its columns in another order or with other names: the "
                                        "rows under it were read by it.", f"第 {part.top + 1} 行又是一行表头，列的顺序或名称不同：它下面的行按这一行读。"))
        filled, asks = _fill_merged(data, ranges or (), part)
        said += filled
        keys = []
        for j, h in enumerate(part.names):
            key = same.get(h, h) if h else ""
            if key and (key in keys or h not in same and key in same.values()):
                key = f"{h} (column {_column_letter(j)})"           # not read here, and the name is taken
            keys.append(key)
            if key and key not in names:
                names.append(key)
        begins, again = len(rows) + 1, set(part.repeated)
        for k in range(part.start, part.end):
            if not k % 256:
                _stop_check()
            row = data[k]
            if row == []:
                continue                # an empty line of a CSV file, or one of the million a cell far down the sheet is padded with
            d = {key: (row[j] if j < len(row) else None) for j, key in enumerate(keys) if key} if row else {}
            # skip full_flow non-material
            rt = d.get("row_type")
            if rt and str(rt) not in ("material", "materials", ""):
                other_types.append({"row": k + 1, "mark": str(d.get("id") or d.get("name") or ""),
                                    "why": f"row_type is {_cell_words(rt)}", "why_zh": f"row_type 是 {_cell_words(rt)}", "kind": "note"})
                continue
            rows.append(d)
            numbers.append(k + 1)
            if k in again:
                repeated.append(len(rows))
        place = {numbers[i - 1]: i for i in range(begins, len(rows) + 1)}
        merged += [{**ask, "at": [place[n] for n in ask["rows"] if n in place]} for ask in asks]
        if len(blocks) > 1:
            side.append((f"{letters[0]} to {letters[1]}", begins, len(rows)))
    unseen, out_of_sight, through = set(hidden_rows), set(hidden_columns), set(struck_rows)
    lines = [(k + 1, " ".join(str(c).strip()[:_LONG_TEXT] for c in data[k] if not _is_empty(c))[:_LONG_TEXT]) for k in range(top) if data[k] and any(not _is_empty(c) for c in data[k])]
    notes = [(k + 1, str(texts[0])) for k, texts in ((k, [c for c in r if not _is_empty(c)]) for k, r in enumerate(_checked(data)) if r and k >= start)
             if len(texts) == 1 and isinstance(texts[0], str)]
    out = rows_to_ir(rows, headers=names, source=source, source_path=source_path, row_numbers=numbers, merged_cells=merged, sheet={
        "repeated": repeated, "hidden_rows": [i for i, n in enumerate(numbers, 1) if n in unseen] if unseen else [],
        "struck": [i for i, n in enumerate(numbers, 1) if n in through] if through else [],
        "hidden": [h for j, h in enumerate(first.names) if h and j in out_of_sight], "title": lines, "notes": notes,
        "side_by_side": side if len(side) > 1 else [], "said": said, "asked": asked})
    _LAST_READING.update({"header_row": top + 1, "header_detected": top > 0, "header_rows": header_rows})
    _LAST_READING["rows_not_used"] = sorted([*(_LAST_READING.get("rows_not_used") or []), *other_types], key=lambda x: x["row"] or 0)
    return out


def _stop_check() -> None:
    from packing_assistant.runtime.cancel import check as cancel_check

    cancel_check()


def western_windows_text(raw: bytes) -> bool:
    """A list saved by an English Excel as plain "CSV" is Windows-1252: "Area (m²)", "1200 × 2400", "Level 5 – North" and
    "Façade" each put one byte above 127 between plain letters. Three of them in a row, or many, is another alphabet or no
    text at all; and when most of the pairs are everyday Chinese characters, a Chinese Excel wrote the file."""
    high = re.findall(rb"[\x80-\xff]+", raw)
    if not high or max(map(len, high)) > 2 or sum(map(len, high)) > 0.25 * len(raw):
        return False
    try:
        raw.decode("cp1252")
    except UnicodeDecodeError:
        return False
    try:
        letters = [c for c in raw.decode("gb18030") if ord(c) > 127]
    except UnicodeDecodeError:
        return True
    return sum(1 for c in letters if len(c.encode("gb2312", "ignore")) == 2) < 0.7 * len(letters)


def _decode_table(raw: bytes, encoding: str) -> Tuple[Optional[str], str]:
    """(the text of a CSV file, the encoding used). UTF-8 first; then GB18030, what a Chinese Excel writes for "CSV", or
    Windows-1252, what an English one writes (western_windows_text): GB18030 would turn "Façade" into rare Chinese
    characters."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    try:
        return raw.decode(encoding), encoding
    except (UnicodeDecodeError, UnicodeError):
        pass
    order = ("cp1252", "gb18030") if western_windows_text(raw) or not re.search(rb"[\x80-\xff]{2}", raw) else ("gb18030", "cp1252")
    for name in order:
        try:
            return raw.decode(name), name
        except UnicodeDecodeError:
            continue
    return None, ""


def _file_problem(code: str, en: str, zh: str) -> Dict[str, Any]:
    entry = _list_problem("file", code, en, zh)
    return {**_reading_record([], {}, [], [], problems=[]), "problems": [{**entry, "rows": []}], "problems_by_row": [entry], "pieces_on_list": 0}


def _delimiter(sample: str) -> str:
    """The sign between the cells of a CSV file. Prefer explicit counts in the first line (Sniffer often fails on short EU
    files); with a title line first, the sign that gives the header with the most columns."""
    first = sample.splitlines()[0] if sample else ""
    for candidate in (";", "\t", ","):
        if first.count(candidate) >= 2:
            return candidate
    best, most = "", 1
    for candidate in (";", "\t", ","):
        data = list(csv.reader(io.StringIO(sample), delimiter=candidate))[:HEADER_SCAN_ROWS]
        fields = max((len(_header_cells(row)) for row in data), default=0)
        if fields > most:
            best, most = candidate, fields
    if best:
        return best
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;").delimiter
    except csv.Error:
        return ","


def load_csv(path: PathLike, encoding: str = "utf-8-sig") -> List[Dict[str, Any]]:
    """A CSV file, read by the same code as a sheet: the units under the header, a title, two header rows, a header that
    stands over two columns and a second table were lost or read wrong here while the same table in .xlsx was right."""
    global _LAST_READING, _LAST_CLEAN_STATS
    path = Path(path)
    text, used = _decode_table(path.read_bytes(), encoding)
    if text is None:
        _LAST_CLEAN_STATS = {}
        _LAST_READING = _file_problem("file_unreadable", "The file cannot be read as text. Open it in Excel, choose Save as, Excel workbook (.xlsx), and use that file.",
                                      "这个文件读不出文字。请在 Excel 里打开，另存为 .xlsx 再用。")
        return []
    data = list(_checked(csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text[:8192]))))
    out = _read_sheet(data, source="csv", source_path=str(path))
    _note_encoding(used)
    return out


def _note_encoding(used: str) -> None:
    if used not in ("gb18030", "cp1252"):
        return
    what = "Chinese (GB18030)" if used == "gb18030" else "Western (Windows-1252)"
    _LAST_READING["assumptions"] = [*_LAST_READING.get("assumptions", []), _assumption(
        f"encoding_{used}", [], f"The file is not in UTF-8. It was read as {what} text. Check that the marks and headers look right.",
        f"文件不是 UTF-8 编码，按{'中文 GB18030' if used == 'gb18030' else '西文 Windows-1252'} 读取。请看一下编号和表头是否正常。")]


_LAYOUT_RE = re.compile(rb"<(?:\w+:)?(mergeCell|row|col)\b([^>]*)>")
_ATTRIBUTE_RE = re.compile(rb"\b(ref|r|hidden|ht|min|max|width)=[\"']([^\"']*)[\"']")


def _sheet_layout(ws: Any) -> Tuple[List[Tuple[int, int, int, int]], set, set]:
    """(merged cells as (min_col, min_row, max_col, max_row), hidden rows, indexes of hidden columns), from the sheet's own
    XML: the read-only reader, used because it stays fast and can be stopped, does not know them. A row that a filter or a
    closed outline hides is in the file like the others."""
    from openpyxl.utils.cell import range_boundaries

    merged: List[Tuple[int, int, int, int]] = []
    rows: set = set()
    columns: set = set()
    last_row = 0
    with ws.parent._archive.open(ws._worksheet_path) as f:
        rest = b""
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            _stop_check()
            text, end = rest + chunk, 0
            for m in _LAYOUT_RE.finditer(text):
                end = m.end()
                kind, given = m.group(1), dict(_ATTRIBUTE_RE.findall(m.group(2)))
                if kind == b"mergeCell":
                    if re.fullmatch(rb"[A-Z]{1,3}[0-9]{1,7}:[A-Z]{1,3}[0-9]{1,7}", given.get(b"ref", b"")):
                        merged.append(range_boundaries(given[b"ref"].decode()))
                    continue
                shut = given.get(b"hidden") in (b"1", b"true")
                if kind == b"row":
                    last_row = int(given[b"r"]) if given.get(b"r", b"").isdigit() else last_row + 1
                    if shut or given.get(b"ht") in (b"0", b"0.0"):
                        rows.add(last_row)
                elif shut and given.get(b"min", b"").isdigit() and given.get(b"max", b"").isdigit():
                    columns.update(range(int(given[b"min"]) - 1, min(int(given[b"max"]), 16384)))
            opened = text.rfind(b"<")
            rest = text[max(end, opened):] if opened >= end and len(text) - opened < 4096 else b""
    return merged, rows, columns


_CELL_RE = re.compile(rb"<(?:\w+:)?(row|c)\b([^>]*?)(/?)>")


def _struck_rows(ws: Any) -> set:
    """Rows of which at least half of the written cells are struck through: a person has deleted them. The values say
    nothing about it, so the sheet's XML is read once more, only when the workbook has a struck font at all."""
    book = ws.parent
    fonts = {n for n, font in enumerate(getattr(book, "_fonts", ())) if getattr(font, "strike", None)}
    styles = {str(n).encode() for n, style in enumerate(getattr(book, "_cell_styles", ())) if style.fontId in fonts}
    if not styles:
        return set()
    counts: Dict[int, List[int]] = {}
    last_row = 0
    with book._archive.open(ws._worksheet_path) as f:
        rest = b""
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            _stop_check()
            text, end = rest + chunk, 0
            for m in _CELL_RE.finditer(text):
                end = m.end()
                if m.group(1) == b"row":
                    number = re.search(rb"\br=[\"'](\d+)[\"']", m.group(2))
                    last_row = int(number.group(1)) if number else last_row + 1
                elif not m.group(3):                    # <c .../> is an empty cell
                    style = re.search(rb"\bs=[\"'](\d+)[\"']", m.group(2))
                    counts.setdefault(last_row, [0, 0])[1 if style and style.group(1) in styles else 0] += 1
            opened = text.rfind(b"<")
            rest = text[max(end, opened):] if opened >= end and len(text) - opened < 4096 else b""
    return {row for row, (plain, through) in counts.items() if through and through >= plain}


def _fill_merged(data: List[Any], ranges: Sequence[Tuple[int, int, int, int]], part: _Part) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Merged data cells: Excel keeps the value in the first cell only, so the other rows looked empty and were lost.
    A mark, a size or a weight counts for every row of the merged range and is filled in; a size also across the size
    columns. A quantity or a total weight merged over several rows may be the total of the rows or
    the figure of each: that is returned as a question. Returns (assumptions, merged figures to ask about)."""
    colmap, headers, (first, last) = build_column_map(part.names), part.names, part.columns
    std = [colmap.get(h, "") if h else "" for h in headers]
    if not any(s in ("id", "name", "part_no") for s in std):         # "Panel Type" merged over its floors: the marks (_settle_mark)
        likely = max((h for h in headers if h), key=_mark_header, default="")
        std = ["id" if h and h == likely and _mark_header(h) > 1 else s for h, s in zip(headers, std)]

    def kind(j: int) -> str:
        s = std[j] if j < len(std) else ""
        if s in ("id", "name", "part_no", "spec", "category"):
            return "mark"
        if s in _SIZE_KEYS or s == "__dims__" or s.startswith(PAIR_PREFIX):
            return "size"
        return {"weight_kg": "weight", "quantity": "quantity", "total_weight_kg": "total weight"}.get(s, "")

    def written(v: Any) -> bool:
        return v not in (None, "") and bool(str(v).strip())

    ranges = [x for x in ranges if part.start < x[1] <= part.end and first <= x[0] - 1 < last]
    own = {}            # rows that have a cell of their own (before filling): the rest is only a tall merged row
    for _c1, r1, _c2, r2 in ranges:
        for r in range(r1 - 1, min(r2, part.end)):
            # a subtotal inside the merged range is no panel either
            cells = data[r][first:last]
            own.setdefault(r, any(written(v) for v in cells) and not any(_reads_as_total(v) for v in cells))
    filled: Dict[str, set] = {}
    asks: List[Dict[str, Any]] = []
    values = {(c1, r1): data[r1 - 1][c1 - 1] for c1, r1, _c2, _r2 in ranges if c1 <= len(data[r1 - 1])}
    for c1, r1, c2, r2 in ranges:
        value, what = values.get((c1, r1)), kind(c1 - 1)
        if not written(value) or not what:
            continue
        kinds = {kind(j) for j in range(c1 - 1, c2)} - {""}
        if len(kinds) > 1 and "mark" in kinds:
            continue            # a heading merged over the whole table
        rows = [r1 - 1] + [r for r in range(r1, min(r2, part.end)) if own.get(r)]
        if what in ("quantity", "total weight"):
            if len(rows) > 1:
                asks.append({"column": "quantity" if what == "quantity" else "total_weight_kg", "header": headers[c1 - 1], "rows": [r + 1 for r in rows], "value": value})
            continue
        for r in rows:
            for j in range(c1 - 1, c2):
                if kind(j) != what or (r, j) == (r1 - 1, c1 - 1) or (what == "mark" and j != c1 - 1):
                    continue
                line = list(data[r]) + [None] * max(0, j + 1 - len(data[r]))
                if not written(line[j]):
                    line[j] = value
                    data[r] = line
                    filled.setdefault(what, set()).update((r1, r + 1))
    if not filled:
        return [], asks
    numbers = sorted(set().union(*filled.values()))
    en, zh = _rows_text(numbers)
    names = {"mark": ("mark or name", "编号或名称"), "size": ("size", "尺寸"), "weight": ("weight", "重量")}
    kinds_en, kinds_zh = (sep.join(names[k][n] for k in names if k in filled) for n, sep in ((0, " and "), (1, "、")))
    return [_assumption("merged_cells_filled", numbers, f"Merged cells: the {kinds_en} in a merged cell was used for every row it covers ({en}).",
                        f"合并单元格：合并格里的{kinds_zh}用于它覆盖的每一行（{zh}）。")], asks


def _sheet_values(ws: Any) -> List[Any]:
    """All rows of a sheet. openpyxl pads the gap before a far row number with empty rows: a run the tool engine timed
    out stops here (the check does nothing outside a timed-out or cancelled run)."""
    # some programs write a wrong used range ("A1") into the sheet, and the read-only reader would stop there
    ws.reset_dimensions()
    return list(_checked(ws.iter_rows(values_only=True)))


def _looks_like_list(data: Sequence[Sequence[Any]]) -> Tuple[bool, int]:
    """(whether the sheet reads as a panel list, its rows with data). A list names its pieces and gives a weight or a
    size, with at least one row that has a figure; a cover, a drawing register or a delivery calendar does not."""
    if not data:
        return False, 0
    h = _choose_header_row(data)
    headers = [str(c or "").strip() for c in data[h]]
    stds = set(build_column_map(headers).values())
    size = any(s in _SIZE_KEYS or s == "__dims__" or s.startswith(PAIR_PREFIX) for s in stds)
    listed = bool(stds & {"id", "name", "part_no", "category", "spec"}) and bool(size or stds & {"weight_kg", "total_weight_kg"}) and (
        size or "quantity" in stds)
    if len(_required_groups(headers) - {"name"}) >= 3:
        listed = True       # quantity, weight and sizes under a mark column we do not know: a list, and the question names the column
    if not listed and h + 1 < len(data):         # "Dimensions" over L / W / D: the labels stand in two rows
        below = set(build_column_map([str(c or "").strip() for c in data[h + 1]]).values())
        listed = bool(stds & {"id", "name", "part_no"}) and bool((stds | below) & {*_SIZE_KEYS, "__dims__"}) and "quantity" in stds
    body = [r for r in _checked(data[h + 1:]) if any(c not in (None, "") and str(c).strip() for c in r)]
    rows = len(body) if listed else sum(1 for r in _checked(data) if any(c not in (None, "") and str(c).strip() for c in r))
    return listed and any(any(_is_number_cell(c) for c in r) for r in body), rows


def _gives_sizes(data: Sequence[Sequence[Any]]) -> bool:
    """Whether a sheet that reads as a list has a column for the size of its panels."""
    labels, _top, _start = _read_header(data, _choose_header_row(data), None)
    return any(std in _SIZE_KEYS or std == "__dims__" or std.startswith(PAIR_PREFIX) for std in build_column_map(labels).values()) or any(
        sum(1 for c in row if _joined_sizes(c) > 1) for row in data[:HEADER_SCAN_LIMIT] if row)


def _sheet_pieces(data: Sequence[Sequence[Any]]) -> Optional[int]:
    """The pieces that a summary adds up to, without its total rows; None when it counts none."""
    labels, _top, start = _read_header(data, _choose_header_row(data), None)
    count = next((labels.index(h) for h, std in build_column_map(labels).items() if std == "quantity"), None)
    if count is None:
        return None
    rows = [r for r in _checked(data[start:]) if r and len(r) > count and not any(isinstance(v, str) and _reads_as_total(v) for v in r)]
    return sum(n for state, n in (_quantity_cell(r[count]) for r in rows) if state == "ok")


#: the other sheets of the program's own "materials" workbook (test/benchmarks/excel): not a second panel list
_WORKBOOK_SHEETS = {"boxes", "container", "containers"}


def load_xlsx(path: PathLike, sheet: Optional[str] = None) -> List[Dict[str, Any]]:
    """One sheet of the workbook: the one the caller names, else "materials", else the sheet that was open when the file
    was saved, else - when that one is a cover - the only sheet that looks like a panel list. The other sheets are
    named in last_reading()["sheets_not_read"]; two lists in one workbook are a problem a person decides."""
    import openpyxl

    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        sheets = [ws for ws in wb.worksheets if hasattr(ws, "_worksheet_path")]
        if not sheets:
            return []
        named = next((ws for ws in sheets if sheet and ws.title == sheet), None)
        ws = named or next((x for x in sheets if x.title == "materials"), None) or next((x for x in sheets if x is wb.active), sheets[0])
        contents = {x.title: _sheet_values(x) for x in sheets}
        looks = {title: _looks_like_list(values) for title, values in contents.items()}
        lists = [title for title, (listed, _n) in looks.items() if listed and not (ws.title == "materials" and title.lower() in _WORKBOOK_SHEETS)]
        opened = ws.title
        # 明细 and 汇总, "Panel List" and "Summary": the sheet without sizes sums the other one up, it is no second list
        sums_up = [] if named or len(lists) < 2 else [title for title in lists if not _gives_sizes(contents[title])]
        if 0 < len(sums_up) < len(lists):
            lists = [title for title in lists if title not in sums_up]
        else:
            sums_up = []
        if named is None and (not looks[ws.title][0] or ws.title in sums_up) and lists:
            ws = next(x for x in sheets if x.title == lists[0])
        title = ws.title
        ranges, hidden_rows, hidden_columns = _sheet_layout(ws)
        struck = _struck_rows(ws)
        hidden = {x.title for x in sheets if getattr(x, "sheet_state", "visible") != "visible"}
    finally:
        wb.close()
    # iter_rows() starts at sheet row 1 and pads the empty rows above the first used one, so data[k] is sheet row
    # k + 1. ws.min_row is the first *used* row: taking it as the offset put every recorded row number (and the
    # merged-header lookup) off by the number of blank rows above the table.
    out = _read_sheet(contents[title], source="xlsx", source_path=str(path), ranges=ranges, hidden_rows=hidden_rows, hidden_columns=hidden_columns, struck_rows=struck)
    _LAST_READING.update({"sheet": title,
                          "sheets_not_read": [{"name": t, "rows": n, "looks_like_list": listed and (t in lists or t == title)}
                                              for t, (listed, n) in looks.items() if t != title and n]})
    if sums_up:
        counted = {t: _sheet_pieces(contents[t]) for t in sums_up}
        read_pieces = _LAST_READING.get("pieces")
        differs = {t: n for t, n in counted.items() if n and n != read_pieces}
        _LAST_READING["assumptions"] = [_assumption(
            "summary_sheet_not_read", [], f"The sheet{'s' if len(sums_up) > 1 else ''} {_and_list(sums_up)} give{'' if len(sums_up) > 1 else 's'} no sizes and "
            f"{'were' if len(sums_up) > 1 else 'was'} not read; the panels are on {_cell_words(title)}."
            + "".join(f" {_cell_words(t)} counts {n:,} pieces, and the rows read add up to {read_pieces:,}." for t, n in differs.items()),
            f"工作表 {_and_list(sums_up, True)} 没有尺寸，没有读；板块按 {_cell_words(title)} 读。" + "".join(
                f"{_cell_words(t)} 写的是 {n:,} 件，读到的各行加起来是 {read_pieces:,} 件。" for t, n in differs.items()), check=bool(differs)), *(_LAST_READING.get("assumptions") or [])]
    if named is None and title != opened and opened not in sums_up:
        _LAST_READING["assumptions"] = [_assumption(
            "sheet_chosen", [], f"The sheet {_cell_words(opened)} is not a panel list, so the sheet {_cell_words(title)} was read.",
            f"工作表 {_cell_words(opened)} 不是板块清单，读的是 {_cell_words(title)}。"), *(_LAST_READING.get("assumptions") or [])]
    if named is None and len(lists) > 1:
        names = [f"{_cell_words(t)} ({looks[t][1]} rows{', hidden' if t in hidden else ''})" for t in lists]
        names_zh = [f"{_cell_words(t)}（{looks[t][1]} 行{'，隐藏' if t in hidden else ''}）" for t in lists]
        entry = _list_problem("sheet", "several_lists", f"{len(lists)} sheets look like a panel list: {', '.join(names)}. The program reads one sheet. Put all panels on one "
                              "sheet, or save the sheet you want as a file of its own.",
                              f"有 {len(lists)} 个工作表都像板块清单：{'、'.join(names_zh)}。程序只读一个工作表。请把板块合到一个工作表，或把要用的那个另存为单独的文件。", ", ".join(lists))
        _LAST_READING["problems"] = [{**entry, "rows": []}, *_LAST_READING["problems"]]
        _LAST_READING["problems_by_row"] = [entry, *_LAST_READING["problems_by_row"]]
    return out


def load_json(path: PathLike) -> List[Dict[str, Any]]:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict):
        data = data.get("materials") or data.get("rows") or data.get("items") or []
    if not isinstance(data, list):
        raise ValueError("JSON must be list or {materials|rows|items: list}")
    # already IR?
    if data and isinstance(data[0], dict) and "length_mm" in data[0] and "name" in data[0]:
        out = []
        for i, m in enumerate(data, 1):
            item = dict(m)
            item.setdefault("id", f"M{i:03d}")
            item.setdefault("quantity", 1)
            meta = dict(item.get("meta") or {})
            meta.setdefault("source", "json")
            meta.setdefault("source_path", str(path))
            meta.setdefault("profile_hint", "generic_table")
            meta.setdefault("confidence", 0.99)
            meta.setdefault("dims_estimated", float(item.get("length_mm") or 0) <= 0)
            item["meta"] = meta
            out.append(item)
        return out
    return rows_to_ir(data, source="json", source_path=str(path))


def load_table(path: PathLike, **kwargs: Any) -> List[Dict[str, Any]]:
    global _LAST_READING
    _LAST_READING = {}  # a PDF or IR-JSON read leaves no stale record from the previous table
    path = Path(path)
    suf = path.suffix.lower()
    if suf in (".csv", ".tsv", ".txt"):
        return load_csv(path)
    if suf in (".xlsx", ".xlsm"):
        return load_xlsx(path, sheet=kwargs.get("sheet"))
    if suf == ".json":
        return load_json(path)
    if suf == ".pdf":
        return load_packing_list_pdf(path)
    raise ValueError(f"unsupported table type: {suf}")


def load_packing_list_pdf(path: PathLike) -> List[Dict[str, Any]]:
    """PDF 装箱单 → IR 行。

    正式装箱单常常没有单件 L×W×H，解析器按品名 + 单重 + 包装类型做工程估算。
    估算出来的尺寸一路会变成柜数，所以每行都带 dims_estimated=True 且把置信度
    压到 0.45，让上层把它和量出来的尺寸区分开。
    """
    from packing_assistant.tools.packing_list_parser import parse_packing_list_pdf

    parsed = parse_packing_list_pdf(path)
    rows: List[Dict[str, Any]] = []
    for m in parsed.get("materials") or []:
        estimated = bool(m.get("dims_estimated"))
        total_kg = float(m.get("total_weight_kg") or 0.0)
        rows.append(
            {
                "id": m.get("id") or "",
                "name": m.get("name") or "",
                "spec": m.get("spec") or "",
                "quantity": int(m.get("quantity") or 1),
                "weight_kg": float(m.get("weight_kg") or 0.0),
                "total_weight_kg": total_kg,
                "length_mm": float(m.get("length_mm") or 0.0),
                "width_mm": float(m.get("width_mm") or 0.0),
                "height_mm": float(m.get("height_mm") or 0.0),
                "part_no": "",
                "category": m.get("category") or "generic",
                "note": m.get("package") or "",
                "meta": {
                    "source": "pdf",
                    "source_path": str(path),
                    "column_map": {},
                    "units_in": {},
                    "confidence": 0.45 if estimated else 0.8,
                    "dims_estimated": estimated,
                    "weight_missing": total_kg <= 0,
                    "profile_hint": "packing_list_pdf",
                    "container_no": m.get("container_no") or "",
                },
            }
        )
    return rows


def ir_to_materials(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """IR → 现有 materials API（去掉 meta 也可保留）。"""
    mats = []
    for m in rows:
        # 数量读不出来的行保持 0，不在这里又升回 1 件
        unknown_qty = bool((m.get("meta") or {}).get("quantity_invalid"))
        mats.append(
            {
                "id": m.get("id"),
                "name": m.get("name"),
                "spec": m.get("spec") or "",
                "quantity": 0 if unknown_qty else int(m.get("quantity") or 1),
                "weight_kg": float(m.get("weight_kg") or 0),
                "total_weight_kg": float(m.get("total_weight_kg") or 0),
                "length_mm": float(m.get("length_mm") or 0),
                "width_mm": float(m.get("width_mm") or 0),
                "height_mm": float(m.get("height_mm") or 0),
                "part_no": m.get("part_no") or "",
                "category": m.get("category") or "generic",
                "note": m.get("note") or "",
                "meta": m.get("meta") or {},
            }
        )
    return mats


def _no_rows_reason(path: "Path") -> str:
    """一行都没解析出来时，说清楚下一步该做什么。"""
    if str(path).lower().endswith(".pdf"):
        return (
            "PDF 里没有识别出物料行：行版式解析是按某一类装箱单调的，"
            "换一种版式就认不出来。请把这份单子另存为 xlsx/csv 再上传，"
            "或提供一份该版式的样本以便补充规则。"
        )
    return "no material rows parsed"


def parse_table_file(path: PathLike, **kwargs: Any) -> Dict[str, Any]:
    """统一入口：文件 → {materials, ir, stats, column_map}。"""
    path = Path(path)
    ir = load_table(path, **kwargs)
    mats = ir_to_materials(ir)
    n_est = sum(1 for m in ir if (m.get("meta") or {}).get("dims_estimated"))
    confs = [(m.get("meta") or {}).get("confidence", 0) for m in ir]
    colmap = {}
    if ir:
        colmap = dict((ir[0].get("meta") or {}).get("column_map") or {})
    clean = last_clean_stats()
    return {
        "ok": bool(mats),
        "path": str(path),
        "materials": mats,
        "ir": ir,
        "column_map": colmap,
        "stats": {
            "n_rows": len(mats),
            "n_dims_estimated": n_est,
            "avg_confidence": round(sum(confs) / len(confs), 3) if confs else 0.0,
            "total_weight_kg": round(sum(float(m.get("total_weight_kg") or 0) for m in mats), 3),
            "n_input_rows": clean.get("n_input_rows"),
            "n_skipped_total": clean.get("n_skipped_total"),
            "n_skip_noise_name": clean.get("n_skip_noise_name"),
            "n_skip_summary_row": clean.get("n_skip_summary_row"),
            "n_skip_zero_qty": clean.get("n_skip_zero_qty"),
            "n_skip_zero_placeholder": clean.get("n_skip_zero_placeholder"),
            "n_invalid_quantity": clean.get("n_invalid_quantity"),
            "clean": clean,
        },
        "errors": [] if mats else [_no_rows_reason(path)],
        # how the sheet was read: header row, units, unread columns, skipped total rows, sheet row per material
        "reading": last_reading(),
    }


def parse_table_bytes(
    data: bytes,
    *,
    filename: str = "upload.csv",
    **kwargs: Any,
) -> Dict[str, Any]:
    """网关上传入口：bytes → 临时文件 → parse_table_file（与 CLI 同一路径）。"""
    import tempfile

    suf = Path(filename or "upload.csv").suffix.lower() or ".csv"
    if suf not in (".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".json", ".pdf"):
        suf = ".csv"
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=suf, prefix="tbl_")
        import os

        with os.fdopen(fd, "wb") as f:
            f.write(data)
        out = parse_table_file(tmp_path, **kwargs)
        out["path"] = filename or out.get("path")
        out["source"] = "upload"
        return out
    except Exception as e:
        return {
            "ok": False,
            "path": filename,
            "materials": [],
            "ir": [],
            "column_map": {},
            "stats": {"n_rows": 0},
            "errors": [f"{type(e).__name__}: {e}"],
        }
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:
                pass


def parse_table_rows(
    rows: Sequence[Dict[str, Any]],
    *,
    headers: Optional[Sequence[Any]] = None,
    source: str = "api_rows",
) -> Dict[str, Any]:
    """已解析的字典行 → 与文件入口相同的返回形状。"""
    ir = rows_to_ir(list(rows), headers=headers, source=source)
    mats = ir_to_materials(ir)
    colmap = {}
    if ir:
        colmap = dict((ir[0].get("meta") or {}).get("column_map") or {})
    n_est = sum(1 for m in ir if (m.get("meta") or {}).get("dims_estimated"))
    clean = last_clean_stats()
    return {
        "ok": bool(mats),
        "path": "",
        "materials": mats,
        "ir": ir,
        "column_map": colmap,
        "stats": {
            "n_rows": len(mats),
            "n_dims_estimated": n_est,
            "total_weight_kg": round(sum(float(m.get("total_weight_kg") or 0) for m in mats), 3),
            "n_input_rows": clean.get("n_input_rows"),
            "n_skipped_total": clean.get("n_skipped_total"),
            "clean": clean,
        },
        "errors": [] if mats else ["no material rows"],
    }


# AUTONOMY_EXTRA_SYNONYMS_V2
for _std, _extra in {
    "name": ("货品名称", "中文品名", "商品名称", "material_name", "article"),
    "quantity": ("装箱数", "包装数量", "包装件数", "pcs"),
    "weight_kg": ("毛重kg", "毛重(kg)", "净重kg", "净重(kg)", "单件重量"),
    "part_no": ("商品编码", "条码", "barcode", "物料号"),
    "length_mm": ("外径", "总长", "全长"),
}.items():
    if _std in COLUMN_SYNONYMS:
        COLUMN_SYNONYMS[_std] = tuple(dict.fromkeys(list(COLUMN_SYNONYMS[_std]) + list(_extra)))
