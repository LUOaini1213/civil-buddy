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


def _norm_header(h: Any) -> str:
    s = str(h or "").strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    return s


# 模糊匹配规则：(子串, 标准字段, 分数)，按顺序命中第一条。
# 分数用来解决一张表里多个表头抢同一个字段的情况——出口装箱单常同时有
# N.W. 与 G.W.，装柜看的是毛重，所以毛重必须赢，而不是看谁排在前面。
_FUZZY_RULES: Tuple[Tuple[str, str, int], ...] = (
    # 合并尺寸列要排在长/宽/高之前，否则「尺寸(长x宽x高)」会被当成长度列
    ("lxwxh", "__dims__", 95),
    ("l*w*h", "__dims__", 95),
    ("l/w/h", "__dims__", 95),
    ("l×w×h", "__dims__", 95),
    # 「长宽高(mm)」此前命中下面的「长」规则，整格 "1200*400*300" 被 _to_float 抹掉
    # 分隔符读成长度 1200400300 mm——不是缺数，是一个看起来像数的错数。
    ("长宽高", "__dims__", 95),
    ("长x宽x高", "__dims__", 95),
    ("长*宽*高", "__dims__", 95),
    ("长/宽/高", "__dims__", 95),
    ("长×宽×高", "__dims__", 95),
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
    ("height", "height_mm", 80),
    ("weight", "weight_kg", 78),
    ("qty", "quantity", 80),
    ("数量", "quantity", 80),
    ("长", "length_mm", 75),
    ("宽", "width_mm", 75),
    ("高", "height_mm", 75),
)


# 出口装箱单最常见的尺寸表头其实是单字母加单位：「L (mm)」「W(cm)」「H/mm」「Len.」。
# 同义词表只收了裸的 l / w / h 和 l_mm 这类下划线写法，模糊规则又按子串匹配
# length / width / height，于是这几种写法一个都对不上——三列尺寸全丢，行以
# 0×0×0 进引擎。单字母不能放进子串规则（任何表头都含字母 l），所以用整词正则。
_SHORT_DIM_RE = re.compile(
    r"^(l|w|h|len|wid|ht|hgt)\.?"
    r"(?:[(\[/_\-]?(?:mm|cm|m|毫米|厘米|米)|[(\[/_\-](?:in|inch|inches|ft|feet|英寸|英尺)|[\"″”])?"
    r"[)\]]?\.?$"
)
# 「Meas. (CBM)」「体积(m3)」是体积列，「Unit of Measurement」是计量单位列，都不是长宽高。
_VOLUME_HEADER_RE = re.compile(r"cbm|m3|m³|volume|体积|立方|unitof|uom|单位")
_SHORT_DIM_FIELDS = {
    "l": "length_mm", "len": "length_mm",
    "w": "width_mm", "wid": "width_mm",
    "h": "height_mm", "ht": "height_mm", "hgt": "height_mm",
}


# Panel and steel schedules abbreviate: "Unit Wt (kg)", "Total Wt (t)", "Mass (kg)", "Depth (mm)", "Thk", "Panel Mark",
# "Nos". None of these mapped before, so a real panel list stopped with missing_weight or no_materials although the
# solver was fine. They are matched as whole words (brackets dropped), and only for a header that nothing above maps,
# so every header that mapped before maps the same. Two exceptions are checked before the substring rules, because
# those rules read them wrong rather than not at all: a header that names a total weight ("Total Weight (kg)" was read
# as the unit weight, i.e. qty times too heavy when it is the only weight column) and a two-dimension header
# ("Width x Height (mm)" was read as a width, and its cell "1500 x 4200" as 15,004,200 mm).
_WORD_SPLIT = re.compile(r"[^a-z0-9]+")
_WEIGHT_WORDS = {"wt", "mass", "weight"}
_THIRD_DIM_WORDS = {"depth", "thk", "thickness"}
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
_COUNT_NOUNS = {"panels", "pcs", "pieces", "units", "items", "crates", "packages", "pkgs"}
# "W x H (mm)", "Width x Height", "L×W": exactly two dimension words joined by x / × / *, then an optional unit
_PAIR_WORD = r"(l|len|length|w|wid|width|h|ht|height|d|depth|thk|thickness)"
_PAIR_HEADER_RE = re.compile(r"^" + _PAIR_WORD + r"[x×*]" + _PAIR_WORD + r"(?:[(\[_/\-]?(?:mm|cm|m)[)\]]?)?$")
_PAIR_FIELD = {"l": "length_mm", "len": "length_mm", "length": "length_mm", "w": "width_mm", "wid": "width_mm",
               "width": "width_mm", "h": "height_mm", "ht": "height_mm", "height": "height_mm"}
PAIR_PREFIX = "__pair:"
THIRD_DIM = "__third__"
THICKNESS = "__thickness__"      # a Chinese 厚 column: see _place_thickness
# a force or a load per area is not a mass: "Self-load (kN)", "Wt (kN/m2)" stay unread and go to a person
_FORCE_UNIT_RE = re.compile(r"[(\[/\s](?:k?n|kn/m2?|kpa|n/mm2?)[)\]\s]|[(\[/\s](?:k?n)$")


def _header_words(raw: Any) -> List[str]:
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(raw or "").lower())
    return [w for w in _WORD_SPLIT.split(s) if w]


def _pair_field(key: str) -> Optional[str]:
    """"wxh(mm)" -> "__pair:width_mm:height_mm"; a depth word in the pair stands for the dimension left over."""
    m = _PAIR_HEADER_RE.match(key)
    if not m:
        return None
    a, b = _PAIR_FIELD.get(m.group(1)), _PAIR_FIELD.get(m.group(2))
    if a and b and a != b:
        return f"{PAIR_PREFIX}{a}:{b}"
    return None


_TOTAL_WORDS = {"total", "ttl", "line"}     # "Total Wt", "Ttl Wt", "Line Wt": the weight of all pieces of the row


def _total_weight_header(raw: Any) -> bool:
    words = set(_header_words(raw))
    return bool(_TOTAL_WORDS & words) and bool(_WEIGHT_WORDS & words)


# A weight per area, length or volume is not the weight of a piece: "Weight (kg/m2)", "kg/m", "每平方米重量", "面重(kg/㎡)".
_PER_SIZE_RE = re.compile(
    r"(?:kgs?|lbs?|t|g|公斤|千克|吨)\s*/\s*(?:m|sqm|sq\.?\s*m|ft|sq\.?\s*ft|sqft|平米|平方|延米|米)(?:[23](?!\d))?(?![a-z])"
    r"|per\s*(?:m[23]?|sqm|metre|meter|square|ft2?|foot)(?![a-z])|每(?:平|立方|延)?米|每平方|单位面积|面重|psf", re.I)


def _per_size_weight(raw: Any) -> bool:
    return bool(_PER_SIZE_RE.search(unicodedata.normalize("NFKC", str(raw or "")).lower()))


# Chinese headers, matched with the unit and the brackets taken off ("重量（吨）" -> 重量, "单重/t" -> 单重); the unit is
# then read from the header as written. Checked only for a header that nothing else maps.
_CN_UNIT_TAIL_RE = re.compile(r"[/_\-]?(?:mm|cm|m|kgs?|t|吨|公斤|千克|毫米|厘米|米|件|块|樘|个|pcs)$")
_CN_TOTAL_WEIGHT_RE = re.compile(r"^(?:总重量?|合计重量?|重量合计|总计重量?|小计重量?|总毛重|总净重|行重量?)$")
_CN_WEIGHT_RE = re.compile(r"^(?:单(?:件|块|个|樘|板|元)?|每[件块个樘]|板块|构件|组件|自|毛|净)?重量?$|^重量/?(?:件|块|个|樘)$")
_CN_QUANTITY_RE = re.compile(r"^(?:总|板块|构件|单元)?(?:块数|樘数|套数|张数|件数|个数)$")
_CN_MARK_RE = re.compile(r"(?:编号|件号|板号|标号|代号)$|^(?:板块|构件|单元|单元板|单元件|组件)(?:号|码|编码)?$")
#: numbers of something else than the piece ("项目编号", "图纸编号", "箱号"): never the panel mark
_CN_NOT_MARK_RE = re.compile(r"项目|工程|合同|图纸|图号|招标|投标|订单|批次|箱|柜|架|楼|层|区|轴|车|厂家|供应商|材料|玻璃|型材|模具|文件|编制")
#: levels and perimeters hold the characters 高 / 长 and are no size of the piece
_CN_NOT_SIZE_RE = re.compile(r"标高|层高|周长|限高|净高")
#: the thickness of the whole panel. "玻璃厚度" is not in it: the glass is not the panel
_CN_THICKNESS = {"厚", "厚度", "板厚", "总厚", "总厚度", "板块厚", "板块厚度", "构件厚度", "单元厚度", "外厚", "深", "深度", "进深"}


def _bare_cn_header(raw: Any) -> str:
    """"重量（吨）" -> 重量, "厚(mm)" -> 厚, "板块 编号" -> 板块编号. Empty when no Chinese is left."""
    s = unicodedata.normalize("NFKC", str(raw or "")).lower()
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]|【[^】]*】", "", s)
    s = re.sub(r"[\s:.*]+", "", s)
    if len(s) > 1:
        s = _CN_UNIT_TAIL_RE.sub("", s) or s
    return s if re.search(r"[\u4e00-\u9fff]", s) else ""


def _cn_field(raw: Any) -> Optional[Tuple[str, int]]:
    s = _bare_cn_header(raw)
    if not s:
        return None
    if s in _CN_THICKNESS:
        return THICKNESS, 74
    if _CN_TOTAL_WEIGHT_RE.match(s):
        return "total_weight_kg", 90
    if _CN_WEIGHT_RE.match(s):
        return "weight_kg", 78
    if _CN_QUANTITY_RE.match(s):
        return "quantity", 78
    if _CN_MARK_RE.search(s) and not _CN_NOT_MARK_RE.search(s):
        return "id", 101
    return None


def _schedule_word_field(raw: Any) -> Optional[Tuple[str, int]]:
    """Whole-word rules for a header nothing else mapped."""
    words = _header_words(raw)
    if not words:
        return None
    ws = set(words)
    if _WEIGHT_WORDS & ws:
        return ("total_weight_kg", 76) if _TOTAL_WORDS & ws else ("weight_kg", 74)
    if _THIRD_DIM_WORDS & ws and len(words) <= 2 and not _LAYER_WORDS & ws:
        return THIRD_DIM, 73 if "depth" in ws else 72
    if words[0] in ("d", "t") and words[1:] in ([], ["mm"], ["cm"], ["m"]) and not re.search(r"[\u4e00-\u9fff]", str(raw)):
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
    if words == ["nos"] or words[:2] == ["no", "off"] or (
        len(words) == 3 and words[:2] in (["no", "of"], ["number", "of"]) and words[2] in _COUNT_NOUNS
    ):
        return "quantity", 70
    return None


def _weight_pref(key: str) -> int:
    """同为 weight_kg 候选时的偏好：毛重 > 未标明 > 净重。"""
    if "g.w" in key or "gross" in key or "毛重" in key:
        return 6
    if "n.w" in key or "net" in key or "净重" in key:
        return -4
    return 0


def _place_thickness(best: Dict[str, Tuple[int, int, str]]) -> None:
    """厚 is the height of a lying panel when 高 is not there (长, 宽, 厚). With 宽, 高, 厚 and no 长 - how a panel is
    written in a Chinese factory list - 高 is the long side: it becomes the length and 厚 the height, and the reading
    says so (height_used_as_length). With 长, 宽 and 高 all there, 厚 is not read."""
    thickness = best.pop(THICKNESS, None)
    if not thickness:
        return
    if "height_mm" not in best:
        best["height_mm"] = thickness
    elif "length_mm" not in best and "width_mm" in best and "__dims__" not in best and not any(k.startswith(PAIR_PREFIX) for k in best):
        best["length_mm"], best["height_mm"] = best["height_mm"], thickness


def _height_used_as_length(colmap: Dict[str, str]) -> Optional[Tuple[str, str]]:
    """(the 高 column read as length, the 厚 column) when _place_thickness swapped them."""
    raw = {std: h for h, std in colmap.items()}
    length, height = raw.get("length_mm", ""), raw.get("height_mm", "")
    if _bare_cn_header(height) in _CN_THICKNESS and "高" in str(length) and "长" not in str(length):
        return length, height
    return None


def build_column_map(headers: Sequence[Any]) -> Dict[str, str]:
    """原表头 → 标准字段。同名字段按分数取优，平手时取靠前的表头。"""
    inv: Dict[str, str] = {}
    for std, syns in COLUMN_SYNONYMS.items():
        for s in syns:
            inv[_norm_header(s)] = std

    best: Dict[str, Tuple[int, int, str]] = {}  # std -> (score, order, raw)
    for order, h in enumerate(headers):
        raw = str(h or "").strip()
        if not raw:
            continue
        key = _norm_header(raw)
        std = inv.get(key)
        score = 100 if std else 0
        if not std:
            short = _SHORT_DIM_RE.match(key)
            if short:
                std, score = _SHORT_DIM_FIELDS[short.group(1)], 92
        if not std:
            pair = _pair_field(key)
            if pair:
                std, score = pair, 93
            elif _total_weight_header(raw) and not _FORCE_UNIT_RE.search(raw.lower()):
                std, score = "total_weight_kg", 90
        if not std:
            for cand, field, sc in _FUZZY_RULES:
                if cand in key:
                    if field == "__dims__" and _VOLUME_HEADER_RE.search(key):
                        continue
                    if field in ("length_mm", "width_mm", "height_mm") and _CN_NOT_SIZE_RE.search(key):
                        continue
                    std, score = field, sc
                    break
        if not std and not _FORCE_UNIT_RE.search(raw.lower()):
            word = _cn_field(raw) or _schedule_word_field(raw)
            if word:
                std, score = word
        if not std:
            continue
        if std in ("weight_kg", "total_weight_kg") and (_FORCE_UNIT_RE.search(raw.lower()) or _per_size_weight(raw)):
            # "Self weight (kN)", "Weight (kg/m2)" matched the plain "weight" rule above: a force or a weight per area
            # is not the weight of a piece, so a person is asked
            continue
        if std == "height_mm" and _bare_cn_header(raw) in _CN_THICKNESS:
            std = THICKNESS
        if std == "weight_kg":
            score += _weight_pref(key)
        cur = best.get(std)
        if cur is None or score > cur[0]:
            best[std] = (score, order, raw)
    _place_thickness(best)
    third = best.pop(THIRD_DIM, None)
    if third and "__dims__" not in best:
        # a depth / thickness column is the one dimension the other headers leave over, and nothing else
        covered = {k for k in ("length_mm", "width_mm", "height_mm") if k in best}
        for k in best:
            if k.startswith(PAIR_PREFIX):
                covered.update(k[len(PAIR_PREFIX):].split(":"))
        left = [k for k in ("length_mm", "width_mm", "height_mm") if k not in covered]
        if len(left) == 1:
            best[left[0]] = third
    ordered = sorted(best.items(), key=lambda kv: kv[1][1])
    return {raw: std for std, (_score, _order, raw) in ordered}


_CELL_UNIT = r"(?:mm|cm|m|inches|inch|in|ft|毫米|厘米|米|英寸|英尺|[\"″”]|['′])"
_DIM_TRIPLE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*" + _CELL_UNIT + r"?\s*[x×*✕/]\s*"
    r"(\d+(?:\.\d+)?)\s*" + _CELL_UNIT + r"?\s*[x×*✕/]\s*"
    r"(\d+(?:\.\d+)?)",
    re.I,
)
_CELL_UNIT_RE = re.compile(r"\d\s*(" + _CELL_UNIT[3:-1] + r")", re.I)
_UNIT_TO_MM = {
    "mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0, "m": 1000.0, "米": 1000.0,
    "in": 25.4, "inch": 25.4, "inches": 25.4, "英寸": 25.4, '"': 25.4, "″": 25.4, "”": 25.4,
    "ft": 304.8, "英尺": 304.8, "'": 304.8, "′": 304.8,
}


def _cells_length_scale(values: Sequence[Any]) -> Optional[float]:
    """单元格自己写了单位（48" / 120cm）且全列一致时，返回乘到 mm 的系数；否则 None。"""
    found = set()
    for v in values:
        m = _CELL_UNIT_RE.search(str(v)) if v is not None else None
        if m:
            found.add(_UNIT_TO_MM[m.group(1).lower()])
    return found.pop() if len(found) == 1 else None


def _parse_dim_triple(v: Any) -> Optional[Tuple[float, float, float]]:
    """从「1200 x 400 x 300」这类合并尺寸单元格里取出三个数。"""
    if v is None:
        return None
    m = _DIM_TRIPLE_RE.search(str(v))
    if not m:
        return None
    try:
        return (float(m.group(1)), float(m.group(2)), float(m.group(3)))
    except ValueError:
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
_CELL_MM = {"mm": 1.0, "millimetre": 1.0, "millimetres": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0,
            "m": 1000.0, "metre": 1000.0, "metres": 1000.0, "meter": 1000.0, "meters": 1000.0, "米": 1000.0,
            "in": 25.4, "inch": 25.4, "inches": 25.4, "英寸": 25.4, '"': 25.4, "ft": 304.8, "feet": 304.8, "foot": 304.8, "英尺": 304.8, "'": 304.8}
_NUMBER_CELL_RE = re.compile(
    r"([+-]?(?:[1-9]\d{0,2}(?:[, ]\d{3})+(?:\.\d+)?|[1-9]\d{0,2}(?:\.\d{3})+,\d+|\d+(?:[.,]\d+)?|\.\d+)(?:e[+-]?\d+)?)(.*)", re.S)
_PER_PIECE_TAIL_RE = re.compile(r"\s*(?:/|per\b|each\b|ea\b|每)\s*(?:pcs?|pieces?|ea|each|panels?|units?|nos?|件|块|樘|个)?\.?$")
_NOTHING_WRITTEN = {"", "-", "--", "—", "–", "/", "."}


def _cell_string(v: Any) -> str:
    """Full-width digits and brackets to ASCII, quote marks for inch and foot kept as such, lower case."""
    text = str(v).replace("″", '"').replace("”", '"').replace("“", '"').replace("′", "'").replace("’", "'")
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()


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


def _cell_sizes(v: Any, n: int) -> Optional[Tuple[Tuple[float, ...], Optional[Tuple[float, ...]]]]:
    """"4.2 m x 1.5 m x 250 mm" / "1,500 x 3,900 mm" -> the n numbers and the factor of each unit, None when the cell
    names no unit. A unit written once, at the end, counts for all. None: not n sizes, or a unit on some of them only."""
    if v is None or isinstance(v, (int, float)):
        return None
    parts = re.split(r"\s*[x×*✕]\s*" if n == 2 else r"\s*[x×*✕/]\s*", _cell_string(v))
    if len(parts) != n:
        return None
    read = [_measure(part, _CELL_MM) for part in parts]
    if any(state != "ok" or number <= 0 for state, number, _f in read):
        return None
    factors = [f for _s, _n, f in read]
    if all(f is None for f in factors) and any(re.search(r"\d,\d{1,2}(?!\d)", part) for part in parts):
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
_QTY_TEXT = re.compile(
    r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE]\+?\d+)?)\s*[A-Za-z一-鿿.]{0,12}"
)


def _quantity_cell(v: Any) -> Tuple[str, int]:
    """数量格 → (状态, 件数)。只有 ok / missing 的件数可用。

    missing  没写 → 1 件，但只有整张表没有数量列时才算数（逐箱列行的装箱单）；有数量列而这一格空着，rows_to_ir 记为问题，不出方案
    ok       正整数
    zero     明写 0：这一行本次不发，调用方跳过并计数——照字面读，不是猜
    invalid  负数 / 小数 / 非数值 / 布尔 / NaN / inf：没有哪种读法是表上写的意思，不猜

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
        s = str(v).strip().strip("　")
        if not s:
            return "missing", 1
        m = _QTY_TEXT.fullmatch(s)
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


def _header_has_length_unit(header: str) -> bool:
    """表头是否明写了长度单位。明写的听表头的，没写才看单元格和量级。"""
    h = _norm_header(header)
    return bool(
        "mm" in h or "cm" in h or h.endswith("_m") or "(m)" in h or "英寸" in h or "英尺" in h
        or h.endswith(('"', "″", "”"))
        or re.search(r"(?:^|[(\[_/).\-])(?:in|inch|inches|ft|feet|foot)(?:$|[)\].])", h)
    )


def _infer_length_scale(header: str, values: List[Optional[float]]) -> float:
    """返回乘到 mm 的系数。"""
    h = _norm_header(header)
    if "mm" in h or "(mm)" in h:
        return 1.0
    if h.endswith("_cm") or "cm" in h or "(cm)" in h:
        return 10.0
    # 英制。此前 "Dimensions (in)" 的 48 会落到下面的量级启发式，被当成 48 米。
    # 单位词必须有分隔符在前、结尾或括号在后，"min" / "origin" 这类词不算。
    if re.search(r"(?:^|[(\[_/).\-])(?:in|inch|inches)(?:$|[)\].])", h) or "英寸" in h or h.endswith(('"', "″", "”")):
        return 25.4
    if re.search(r"(?:^|[(\[_/).\-])(?:ft|feet|foot)(?:$|[)\].])", h) or "英尺" in h:
        return 304.8
    if h.endswith("_m") or "(m)" in h or h in ("length_m", "width_m", "height_m", "长m", "长(m)"):
        return 1000.0
    # 启发式：中位值 < 30 → 可能是 m；< 300 且字段叫 length → cm 少见，按 mm
    nums = [x for x in values if x is not None and x > 0]
    if not nums:
        return 1.0
    nums_sorted = sorted(nums)
    mid = nums_sorted[len(nums_sorted) // 2]
    if mid <= 25:
        return 1000.0  # meters
    if mid <= 300 and ("m" in h and "mm" not in h):
        return 1000.0
    return 1.0


def _infer_weight_scale(header: str, values: List[Optional[float]]) -> float:
    """返回乘到 kg 的系数。注意：不可用 `'t' in header`（weight 含字母 t）。"""
    h = _norm_header(header)
    raw = str(header or "")
    # 磅。英制表里尺寸是英寸、重量是磅；只换算尺寸不换算重量，会得到一个尺寸对、
    # 重量高估 2.2 倍的方案，和吨当公斤是同一类错。
    if "kg" not in h and (re.search(r"(?:^|[(\[_/).\-])(?:lb|lbs|pound|pounds)(?:$|[)\].])", h) or "磅" in raw):
        return 0.45359237
    # 明确吨：_t / (t) / 吨 / weight_t / 单重t
    # 只排除 kg。上面的正则已要求 t 是独立词元（^t / _t / 结尾 t / "(t)"），
    # "weight" 里的字母 t 不满足该条件，无需再排除；排除它会让 "Gross Weight (t)"
    # 规范化后的 "grossweight(t)" 落回 1.0，把吨当公斤，1000 倍少报。
    if "吨" in raw:
        return 1000.0
    # "Unit Weight (tonnes)", "Mass (MT)": the unit spelled out fell through to the size heuristic and 0.45 t was read as 0.45 kg
    if "kg" not in h and re.search(r"(?:^|[(\[_/).\-])(?:tonnes?|tons?|mt)(?:$|[)\].])", h):
        return 1000.0
    if re.search(r"(^|_)(t)($|[^a-z])", h) or h.endswith("_t") or "(t)" in h:
        if "kg" not in h:
            return 1000.0
    if (
        h in ("weight_t", "total_t", "单重t", "总重t", "吨")
        or h.endswith("weight_t")
        or (h.endswith("_t") and "weight" in h)
    ):
        return 1000.0
    # a Chinese header with the unit behind it and no bracket: "重量t", "毛重/t"
    if "kg" not in h and re.search(r"[\u4e00-\u9fff/]\(?(?:t|tons?|tonnes?|mt)\)?$", h):
        return 1000.0
    # 克（非 kg）— 避免 "kg" 被误判
    if "kg" not in h and (h.endswith("_g") or h.endswith("(g)") or "(g)" in h):
        return 0.001
    nums = [x for x in values if x is not None and x > 0]
    if nums:
        mid = sorted(nums)[len(nums) // 2]
        if mid > 50000:
            return 0.001
    return 1.0


def _header_has_weight_unit(header: str) -> bool:
    """Whether the header itself names the unit of the weight ("kg", "(t)", "吨", "lbs")."""
    h = _norm_header(header)
    return bool("kg" in h or re.search(r"公斤|千克|吨|磅|克", h)
                or re.search(r"(?:^|[(\[_/).\-\u4e00-\u9fff])(?:t|tons?|tonnes?|mt|lbs?|pounds?|g)(?:$|[)\].])", h)
                and not re.match(r"^[gn]\.?w\.?t?\.?$", h))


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
    r"^(?:grand\s*|sub[\s\-]*)?totals?(?:\s*$|\s*[:：(=]|\s*[\-–](?:\s|$)|\s+(?:for|of|on|this|page|sheet|level|lvl|floor|block|"
    r"elevation|zone|l\d+|weight|wt|mass|qty|quantity|kg|t|pcs|nos|panels|items)\b)",
    re.I,
)


def last_clean_stats() -> Dict[str, Any]:
    """返回最近一次 rows_to_ir 的清洗计数。"""
    return dict(_LAST_CLEAN_STATS)


def last_reading() -> Dict[str, Any]:
    """How the last rows_to_ir / load_* call read its table (see _LAST_READING)."""
    return json.loads(json.dumps(_LAST_READING, default=str))


def _is_summary_label(v: Any) -> bool:
    return v is not None and not isinstance(v, (int, float)) and bool(_SUMMARY_LABEL_RE.match(str(v).strip()))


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
                      r"end of (?:list|table|schedule))\b|^(?:编制|制表|审核|审批|批准|复核|校对|日期|签字|签名|备注|说明|注)", re.I)
_CN_SUMMARY_RE = re.compile(r"^(?:本页|本层|本批|本区|总)?(?:合计|小计|总计|汇总|累计|共计)\s*(?:$|[:：(（\d])|^\S{1,8}\s*(?:小计|合计)$")


def _reads_as_total(text: Any) -> bool:
    """"TOTAL", "Sub-total L5", "Level 5 total", "合计", "5F小计". Asked only of a row that gives no size."""
    return _is_summary_label(text) or (isinstance(text, str) and bool(
        _CN_SUMMARY_RE.match(text.strip()) or re.fullmatch(r".{1,30}\s(?:sub[\s\-]*)?total\s*[:.]?", text.strip(), re.I)))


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


def _sizes_of(v: Any, n: int) -> Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]:
    """(the n numbers of a combined size cell, the factor of each unit when the cell names units). (None, None) when it
    is no such cell, or names a unit for some of the sizes only ("4.2m x 1.5m x 250")."""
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


def _weight_problem(problem: Any, i: int, who: str, unread: Dict[str, Tuple[str, Any]], has_column: bool) -> None:
    state, cell = unread.get("weight", ("missing", None))
    if state == "unit":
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
                  colmap: Dict[str, str], std_to_raw: Dict[str, str]) -> None:
    """Names the column and the cell of a size that is missing, in the words of the sheet."""
    if "size" in unread:
        cell = unread["size"][1]
        problem(i, who, "size", cell, "size_unreadable",
                f": the size {_cell_words(cell)} is not read. Write all sizes in mm, for example '4200 x 1500 x 250'.",
                f"：尺寸 {_cell_words(cell)} 读不出来。请都用 mm 写，例如“4200 x 1500 x 250”。")
        return
    combined = next((h for h, std in colmap.items() if std == "__dims__" or std.startswith(PAIR_PREFIX)), None)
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
    elif combined and not bad and std_to_raw.get("__dims__"):
        problem(i, who, "size", None, "missing_size", f" has no value under {_cell_words(combined)}. Write the sizes in mm, for example '4200 x 1500 x 250'.",
                f"的 {_cell_words(combined)} 是空的。请用 mm 写上尺寸，例如“4200 x 1500 x 250”。")


def _judge_dropped_rows(rows: Sequence[Dict[str, Any]], dropped: Sequence[Tuple[int, str, str]], std_to_raw: Dict[str, str],
                        out: Sequence[Dict[str, Any]], summary_rows: List[Dict[str, Any]], number_of: Any,
                        problem: Any) -> Tuple[List[Dict[str, Any]], set]:
    """Every row the reader left out, with the reason. A row that names a piece or holds a quantity, a weight or a size
    is cargo whose figures are missing: a problem that stops the plan. A heading, a note, a repeated header and a row
    with quantity 0 are only listed. Returns (rows_not_used, positions of total rows without a label)."""
    marks = [str(v) for m in out for v in (m.get("id"), m.get("name")) if v and not re.fullmatch(r"row \d+", str(v))]
    shapes, kept_headings = {_mark_shape(v) for v in marks}, any(_HEADING_RE.match(v.strip()) for v in marks)
    figures = [k for k in ("quantity", "weight_kg", "total_weight_kg", "__dims__", *_SIZE_KEYS) if k in std_to_raw]
    figure_columns = [std_to_raw[k] for k in figures] + [h for std, h in std_to_raw.items() if std.startswith(PAIR_PREFIX)]
    size_columns = [h for std, h in std_to_raw.items() if std in _SIZE_KEYS or std == "__dims__" or std.startswith(PAIR_PREFIX)]
    weight_columns = [std_to_raw[k] for k in ("weight_kg", "total_weight_kg") if k in std_to_raw]
    named = any(k in std_to_raw for k in ("name", "id", "part_no", "category", "spec"))
    not_used: List[Dict[str, Any]] = []
    totals: set = set()

    def written(v: Any) -> bool:
        return v is not None and _cell_string(v) not in _NOTHING_WRITTEN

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
        cells = {h: v for h, v in r.items() if isinstance(h, str) and written(v)}
        if not cells:
            continue
        # named by the mark, as every other question; a row without one by its name
        label = next((str(r.get(std_to_raw[k])).strip() for k in ("id", "part_no") if k in std_to_raw and written(r.get(std_to_raw[k]))
                      and _norm_header(std_to_raw[k]) not in _SERIAL_KEYS), label)

        def leave(mark: str, en: str, zh: str) -> None:
            not_used.append({"row": row_no, "mark": mark, "why": en, "why_zh": zh})

        repeated = [h for h, v in cells.items() if h in std_to_raw.values() and _norm_header(v) == _norm_header(h)]
        if len(repeated) >= 2:
            leave("", "the header again", "重复的表头")
            continue
        if why == "zero_quantity":
            leave(label, "the quantity is 0", "数量是 0")
            continue
        filled = [h for h in figure_columns if number(h)]
        said = [h for h in figure_columns if written(r.get(h)) and _cell_string(r.get(h)) not in ("0", "0.0")]
        lone = str(next(iter(cells.values()))).strip() if len(cells) == 1 else ""
        texts = [str(v).strip() for v in cells.values() if isinstance(v, str)]
        if why == "no_name" and not any(h in filled for h in size_columns) and (
                any(_reads_as_total(t) for t in texts) or _is_unlabelled_sum(r, std_to_raw, out)):
            label = next((t for t in texts if _reads_as_total(t)), "(no label)")
            summary_rows.append({"row": row_no, "text": label})
            totals.add(i)
            continue
        mark = label or (lone if not filled else "")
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
        leave(_cell_words(mark or texts[0] if texts else "", 60).strip("'"), "read as a heading or a note: no quantity, weight or size in the row",
              "按标题或备注处理：这一行没有数量、重量和尺寸")
    return not_used, totals


def _is_unlabelled_sum(r: Dict[str, Any], std_to_raw: Dict[str, str], out: Sequence[Dict[str, Any]]) -> bool:
    """A row without mark whose quantity (or total weight) is the sum of the rows kept: the total row, not cargo."""
    count = _quantity_cell(r.get(std_to_raw["quantity"])) if "quantity" in std_to_raw else ("missing", 0)
    if len(out) > 1 and count[0] == "ok":
        return count[1] == sum(int(m["quantity"]) for m in out)
    state, value, _factor = _measure(r.get(std_to_raw["total_weight_kg"]), _CELL_KG) if "total_weight_kg" in std_to_raw else ("missing", 0.0, None)
    total = sum(float(m["total_weight_kg"]) for m in out)
    return len(out) > 1 and state == "ok" and total > 0 and any(math.isclose(value * f, total, rel_tol=1e-3) for f in (1.0, 1000.0))


#: unread headers that may hold the number of pieces; asked about only when no quantity column was found
_MAY_BE_QUANTITY = {"no", "nr", "number", "num", "total", "amount", "pieces", "panels", "units", "总数", "数目", "合计"}


def _missing_columns(headers: Sequence[Any], colmap: Dict[str, str], rows: Sequence[Dict[str, Any]],
                     name_from: Optional[str], out: Sequence[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
    """What the list lacks as a whole, named once: the mark column, the weight column, a size column, or a column that
    may be the quantity. The old hint asked to rename a weight or size column when the mark was the one not found."""
    std_to_raw = {std: h for h, std in colmap.items()}
    unread = [h for h in (str(x or "").strip() for x in headers) if h and h not in colmap]
    shown = ", ".join(_cell_words(h) for h in unread[:6]) + (f" and {len(unread) - 6} more" if len(unread) > 6 else "")
    not_read = (f" Columns not read: {shown}.", f"没有读的列：{shown}。") if unread else ("", "")
    missing: List[Dict[str, Any]] = []

    def add(field: str, code: str, en: str, zh: str, value: Any = None) -> None:
        missing.append({"row": None, "mark": "", "field": field, "value": value, "code": code, "item": None, "text": en, "text_zh": zh})

    if not colmap:
        add("list", "no_header", "No header row was found. The list needs one row with the column names, for example: Panel Mark, Qty, "
            "Unit Wt (kg), Length (mm), Width (mm), Thickness (mm).",
            "没有找到表头。清单需要一行列名，例如：板块编号、数量、单重(kg)、长(mm)、宽(mm)、厚(mm)。")
        return missing
    if name_from is None and "name" not in std_to_raw:
        texty = next((h for h in unread if sum(1 for r in rows if re.search(r"[^\W\d_]", str(r.get(h) or ""))) * 2 > len(rows)), None)
        en = f"Rename the column {_cell_words(texty)} to 'Panel Mark' if it holds the mark." if texty else "Rename the column that holds it to 'Panel Mark'."
        zh = f"如果 {_cell_words(texty)} 一列是编号，请把表头改成“板块编号”。" if texty else "请把那一列的表头改成“板块编号”。"
        add("mark", "missing_mark_column", "No column with the panel mark or name was found. " + en + not_read[0], "没有找到板块编号或名称列。" + zh + not_read[1])
    if "weight_kg" not in std_to_raw and "total_weight_kg" not in std_to_raw:
        per = next((h for h in unread if _per_size_weight(h)), None)
        en = f" {_cell_words(per)} is a weight per area or length, not the weight of a panel." if per else ""
        zh = f"{_cell_words(per)} 是每平方米或每米的重量，不是一块板的重量。" if per else ""
        add("weight", "missing_weight_column", "No weight column was found." + en + " Name the column with the weight of one panel 'Unit Wt (kg)'." + not_read[0],
            "没有找到重量列。" + zh + "请把单件重量那一列的表头写成“单重(kg)”。" + not_read[1])
    have = {k for k in _SIZE_KEYS if k in std_to_raw}
    for std in colmap.values():
        if std.startswith(PAIR_PREFIX):
            have.update(std[len(PAIR_PREFIX):].split(":"))
    if "__dims__" not in std_to_raw and len(have) < 3 and not (out and all(min(float(m[k]) for k in _SIZE_KEYS) > 0 for m in out)):
        found = [h for h, std in colmap.items() if std in _SIZE_KEYS or std.startswith(PAIR_PREFIX)]
        names = " and ".join(_cell_words(h) for h in found)
        en = (f"The third size of the panel was not found; the list gives {names}. Name the missing column, for example 'Thickness (mm)' or 'Length (mm)'."
              if len(have) == 2 else "The sizes of the panel were not all found" + (f"; the list gives {names}" if found else "")
              + ". The list needs three columns, for example 'Length (mm)', 'Width (mm)' and 'Thickness (mm)'.")
        zh = (f"只找到 {names.replace(' and ', '、')}，缺第三个尺寸。请给那一列写上表头，例如“厚(mm)”或“长(mm)”。" if len(have) == 2 else
              "尺寸列不全" + (f"，只找到 {names.replace(' and ', '、')}" if found else "") + "。需要三列，例如“长(mm)”“宽(mm)”“厚(mm)”。")
        add("size", "missing_size_column", en + not_read[0], zh + not_read[1])
    if "quantity" not in std_to_raw:
        for h in [*unread, *(x for x in (std_to_raw.get("id"),) if x)]:
            if _norm_header(h).rstrip(".:") not in _MAY_BE_QUANTITY and not h.endswith(", no header"):
                continue
            values = [r.get(h) for r in rows if r.get(h) not in (None, "")]
            numbers = [int(v) if isinstance(v, (int, float)) and float(v).is_integer() else int(v) if re.fullmatch(r"\d+", str(v).strip()) else None for v in values]
            if len(numbers) > 1 and None not in numbers and any(b <= a for a, b in zip(numbers, numbers[1:])):
                add("quantity", "quantity_column_unclear", f"No quantity column was found, and the numbers under {_cell_words(h)} do not count the rows. "
                    "If they are the number of pieces, rename the column to 'Qty'.",
                    f"没有找到数量列，而 {_cell_words(h)} 一列的数字不是行号。如果是件数，请把表头改成“数量”。")
    return missing


def _reading_record(headers: Sequence[Any], colmap: Dict[str, str], rows: Sequence[Dict[str, Any]], out: Sequence[Dict[str, Any]], *,
                    problems: Sequence[Dict[str, Any]], units: Sequence[Dict[str, Any]] = (), name_from: Optional[str] = None,
                    summary_rows: Sequence[Dict[str, Any]] = (), rows_not_used: Sequence[Dict[str, Any]] = (),
                    kept_rows: Optional[Sequence[Optional[int]]] = None) -> Dict[str, Any]:
    """The dict of last_reading(). problems is what a person reads (_grouped); problems_by_row the same row by row,
    with "item", the position of the row in the materials (None: the row is not among them)."""
    whole = _missing_columns(headers, colmap, rows, name_from, out) if rows else []
    unread = [h for h in (str(x or "").strip() for x in headers) if h and h not in colmap and h != "row_type"]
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
        "problems": [{**p, "rows": []} for p in whole] + _grouped(problems),
        "problems_by_row": [*whole, *problems],
        "unread_columns_digest": digest,
    }


def _assumption(code: str, rows: Sequence[Any], en: str, zh: str) -> Dict[str, Any]:
    return {"code": code, "text": en, "text_zh": zh, "rows": sorted({int(n) for n in rows if n})}


_UNIT_NAMES = {("to_mm", 1.0): "mm", ("to_mm", 10.0): "cm", ("to_mm", 1000.0): "m", ("to_mm", 25.4): "inches", ("to_mm", 304.8): "feet",
               ("to_kg", 1.0): "kg", ("to_kg", 1000.0): "t", ("to_kg", 0.001): "g", ("to_kg", 0.45359237): "lb"}


def _assumptions(rows: Sequence[Dict[str, Any]], out: Sequence[Dict[str, Any]], std_to_raw: Dict[str, str], units: Sequence[Dict[str, Any]],
                 conversions: Dict[str, List[Tuple[Optional[int], str]]], swapped: Optional[Tuple[str, str]],
                 numbers: Sequence[Optional[int]], summary_at: set) -> List[Dict[str, Any]]:
    """What the reader took for granted, one sentence each: shown with every plan."""
    found: List[Dict[str, Any]] = []
    if out and "quantity" not in std_to_raw:
        n = len(out)
        found.append(_assumption("quantity_column_missing", [], f"No quantity column was found: each row is counted as 1 piece ({n} row{'s' if n != 1 else ''} = "
                                 f"{n} piece{'s' if n != 1 else ''}).", f"没有找到数量列：每行按 1 件算（{n} 行 = {n} 件）。"))
    if swapped:
        high, thick = (_cell_words(x) for x in swapped)
        found.append(_assumption("height_used_as_length", [], f"The list has no length column: {high} is taken as the length and {thick} as the thickness.",
                                 f"清单没有“长”这一列：把 {high} 当作长，{thick} 当作厚。"))
    if conversions:
        items = [pair for pairs in conversions.values() for pair in pairs]
        at = [n for n, _text in items]
        en, zh = _rows_text([n for n in dict.fromkeys(at)] if any(at) else at)
        examples = "; ".join(pairs[0][1] for pairs in conversions.values())
        found.append(_assumption("cell_unit_converted", at, f"Units written in the cells were used ({en}), for example {examples}.",
                                 f"按格子里写的单位换算（{zh}），例如 {examples}。"))
    for key, has_unit in (("to_mm", _header_has_length_unit), ("to_kg", _header_has_weight_unit)):
        table = _CELL_MM if key == "to_mm" else _CELL_KG
        silent: Dict[float, List[str]] = {}
        for u in units:
            if key not in u or has_unit(u["column"]):
                continue
            cells = [r.get(u["column"]) for r in rows if r.get(u["column"]) not in (None, "")]
            own = [_CELL_UNIT_RE.search(str(c)) if key == "to_mm" else _measure(c, table)[2] for c in cells]
            if cells and not all(own):
                silent.setdefault(float(u[key]), []).append(_cell_words(u["column"]))
        for factor, columns in silent.items():
            unit, many = _UNIT_NAMES.get((key, factor), f"x{factor:g}"), len(columns) > 1
            found.append(_assumption("unit_assumed", [], f"The column{'s' if many else ''} {', '.join(columns)} name{'' if many else 's'} no unit: read as {unit}.",
                                     f"{'、'.join(columns)} 没有写单位：按 {unit} 读。"))
    found += _total_row_check(rows, out, std_to_raw, numbers, summary_at)
    return found


def _total_row_check(rows: Sequence[Dict[str, Any]], out: Sequence[Dict[str, Any]], std_to_raw: Dict[str, str],
                     numbers: Sequence[Optional[int]], summary_at: set) -> List[Dict[str, Any]]:
    """The list's own total row against the rows read. A difference is shown, not decided: the sum may be old."""
    if "quantity" not in std_to_raw:
        return []
    totals = []
    for i in sorted(summary_at):
        r = rows[i - 1]
        label = " ".join(str(v) for v in r.values() if isinstance(v, str)).lower()
        state, count = _quantity_cell(r.get(std_to_raw["quantity"]))
        if state == "ok" and not re.search(r"sub|小计", label):
            totals.append((bool(re.search(r"grand|总计|总合计", label)), numbers[i - 1], count))
    grand = [t for t in totals if t[0]] or totals
    pieces = sum(int(m["quantity"]) for m in out)
    if len(grand) != 1 or grand[0][2] == pieces:
        return []
    _g, row, count = grand[0]
    where = f"row {row}" if row else "the total row"
    return [_assumption("total_row_differs", [row], f"The total in {where} says {count:,} pieces, but the rows read add up to {pieces:,}. Check the list.",
                        f"{f'第 {row} 行' if row else '合计行'}写的是 {count:,} 件，但读到的各行加起来是 {pieces:,} 件。请核对清单。")]


def rows_to_ir(
    rows: Sequence[Dict[str, Any]],
    *,
    headers: Optional[Sequence[Any]] = None,
    source: str = "dict",
    source_path: str = "",
    profile_hint: str = "generic_table",
    row_numbers: Optional[Sequence[int]] = None,
    merged_cells: Sequence[Dict[str, Any]] = (),
) -> List[Dict[str, Any]]:
    """字典行列表 → MaterialTableIR（同时兼容现有 materials API）。

    row_numbers: the sheet row of each input row, when the caller read a sheet; recorded in last_reading().
    merged_cells: quantity and total-weight cells merged over several rows ({"column", "rows", "value"}): whether the
    number counts for each row or for all of them together is a question to a person (see _fill_merged)."""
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
            nothing = {"row": None, "mark": "", "field": "list", "value": None, "code": "no_rows", "item": None,
                       "text": "The list has a header but no rows with panels under it.", "text_zh": "清单只有表头，下面没有板块行。"}
            _LAST_READING = _reading_record(headers, colmap, [], [], problems=[nothing] if colmap else _missing_columns(headers, colmap, [], None))
        return []

    if headers is None:
        # 保留首次出现顺序
        seen: List[str] = []
        for r in rows:
            for k in r.keys():
                if k not in seen:
                    seen.append(str(k))
        headers = seen

    colmap = build_column_map(list(headers))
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
    kept_rows: List[Optional[int]] = []
    summary_rows: List[Dict[str, Any]] = []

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

    def length_scale(std: str, numbers: List[Optional[float]], cells: Sequence[Any]) -> float:
        header = std_to_raw.get(std, std)
        if _header_has_length_unit(header):
            return _infer_length_scale(header, numbers)
        by_cells = _cells_length_scale(cells)
        plain = sorted(x for x in numbers if x is not None and x > 0)
        if by_cells and not (plain and plain[len(plain) // 2] * by_cells > MAX_SIZE_MM):
            return by_cells
        return _infer_length_scale(header, numbers)         # "4.2 m" in one cell and "4200" in the next: 4200 is no metres

    len_scale = {std: length_scale(std, series(std), raw_cells(std))
                 for std in ("length_mm", "width_mm", "height_mm")}
    # the size that a depth / thickness header gave: it may be thin, the other two are the face
    thin_key = next((k for k in _SIZE_KEYS if k in std_to_raw and (
        _bare_cn_header(std_to_raw[k]) in _CN_THICKNESS or (_schedule_word_field(std_to_raw[k]) or ("",))[0] == THIRD_DIM)), None)
    # "W 1200, H 2400, T 4" without units: a thickness of 4 beside sizes in mm is 4 mm. Only its small number said metres.
    for std in {thin_key, "height_mm"} & set(std_to_raw):
        if len_scale[std] == 1000.0 and not _header_has_length_unit(std_to_raw[std]) and not _cells_length_scale(raw_cells(std)):
            plain = sorted(x for x in series(std) if x is not None and x > 0)
            others = [len_scale[k] for k in _SIZE_KEYS if k in std_to_raw and k != std]
            if plain and plain[len(plain) // 2] >= 1.0 and others and all(f == 1.0 for f in others):
                len_scale[std] = 1.0
    wt_scale = _infer_weight_scale(std_to_raw.get("weight_kg", "weight_kg"), series("weight_kg"))
    tw_scale = _infer_weight_scale(
        std_to_raw.get("total_weight_kg", "total_weight_kg"), series("total_weight_kg")
    )

    # 合并尺寸列：先整表解析一遍，用所有数字一起推单位，避免逐行各推各的
    dims_raw_h = std_to_raw.get("__dims__")
    dims_cells: List[Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]] = (
        [_sizes_of(r.get(dims_raw_h), 3) for r in rows] if dims_raw_h else []
    )
    dims_scale = 1.0
    if dims_raw_h:
        _flat = [x for tri, own in dims_cells if tri and not own for x in tri]
        dims_scale = length_scale("__dims__", _flat, [r.get(dims_raw_h) for r in rows])
    # two-dimension columns ("W x H (mm)": "1500 x 4200"), unit inferred over the whole column like the triple above
    pair_vals: Dict[str, List[Tuple[Optional[Tuple[float, ...]], Optional[Tuple[float, ...]]]]] = {}
    pair_scale: Dict[str, float] = {}
    for raw_h, _fields in pair_cols:
        pair_vals[raw_h] = [_sizes_of(r.get(raw_h), 2) for r in rows]
        _flat = [x for p, own in pair_vals[raw_h] if p and not own for x in p]
        cells = [r.get(raw_h) for r in rows]
        pair_scale[raw_h] = (_infer_length_scale(raw_h, _flat) if _header_has_length_unit(raw_h)
                             else _cells_length_scale(cells) or _infer_length_scale(raw_h, _flat))

    out: List[Dict[str, Any]] = []
    problems: List[Dict[str, Any]] = []
    conversions: Dict[str, List[Tuple[Optional[int], str]]] = {}
    dropped: List[Tuple[int, str, str]] = []            # (input position, why the loop left the row out, its label)
    summary_at: set = set()                             # input positions of the total rows
    merged_at = {(c["column"], n): c for c in merged_cells for n in c["rows"]}

    def number_of(i: int) -> Optional[int]:
        return row_numbers[i - 1] if row_numbers is not None and i - 1 < len(row_numbers) else None

    def problem(i: int, mark: str, field: str, value: Any, code: str, en: str, zh: str, **more: Any) -> None:
        head_en, head_zh = _label(number_of(i), mark)
        problems.append({"row": number_of(i), "mark": mark, "field": field, "value": None if value is None else str(value)[:80],
                         "code": code, "item": None, "text": head_en + en, "text_zh": head_zh + zh, **more})

    def convert(i: int, field: str, cell: Any, value: float, unit: str) -> None:
        conversions.setdefault(field, []).append((number_of(i), f"{_cell_words(cell)} = {_plain(value)} {unit}"))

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

        summary = next((c for c in (got.get("name"), got.get("id")) if _reads_as_total(c)), None)
        sized = any(_cell_string(v) not in _NOTHING_WRITTEN for k, v in got.items() if v is not None and (      # a dash is no size
            k in ("length_mm", "width_mm", "height_mm", "__dims__") or k.startswith(PAIR_PREFIX)))
        if summary is not None and not sized:
            clean_stats["n_skip_summary_row"] += 1
            summary_rows.append({"row": row_no, "text": str(summary).strip()})
            summary_at.add(i)
            continue
        name = got.get("name") if name_from is None else r.get(name_from)
        if name is None or str(name).strip() == "" or str(name).strip("\u3000 \t") == "":
            # the mark (or the part number) is there and only the description is empty: the mark is the name
            mark_only = next((str(c).strip() for c in (got.get("id"), got.get("part_no")) if c is not None and str(c).strip()), "")
            has_data = any(got.get(k) not in (None, "") for k in ("weight_kg", "total_weight_kg", "__dims__", *_SIZE_KEYS))
            if not (mark_only and has_data):
                clean_stats["n_skip_empty_name"] += 1
                dropped.append((i, "no_name", mark_only))
                continue
            name = mark_only
        name_s = str(name).strip().strip("\u3000")
        # 噪声行：整行注释/占位（禁止用「表头」「跳过」等子串误杀真货名）
        if name_s.startswith("#") or name_s.startswith("//"):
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

        qty_state, qty = _quantity_cell(got.get("quantity"))
        # 显式 0 数量：噪声，不升成 1
        if qty_state == "zero":
            clean_stats["n_skip_zero_qty"] += 1
            dropped.append((i, "zero_quantity", name_s))
            continue
        # 写了但读不出件数：行留下、如实标记，由闸门转人工（同 weight_missing）。
        # 既无尺寸又无重量的仍按下面的全零占位行丢弃——那是噪声，不是货。
        quantity_invalid = qty_state == "invalid"

        unread: Dict[str, Tuple[str, Any]] = {}          # field -> (state, cell) of a cell that is not one usable number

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
            if factor and factor != (_infer_length_scale(std_to_raw[std], []) if _header_has_length_unit(std_to_raw[std]) else 1.0):
                convert(i, std, got.get(std), mm, "mm")
            return mm

        L, W, H = dim("length_mm"), dim("width_mm"), dim("height_mm")
        _stray, _own = _sizes_of(got.get("length_mm"), 3)
        if _stray and L <= 0 and W <= 0 and H <= 0:
            L, W, H = (round(x * f, 3) for x, f in zip(_stray, _own or [len_scale["length_mm"]] * 3))
        if dims_raw_h and (L <= 0 or W <= 0 or H <= 0):
            tri, own = dims_cells[i - 1] if i - 1 < len(dims_cells) else (None, None)
            if tri is None and got.get("__dims__") not in (None, "") and _cell_string(got.get("__dims__")) not in _NOTHING_WRITTEN:
                unread["size"] = ("unreadable", got.get("__dims__"))
            if tri:
                cand = [round(x * f, 3) for x, f in zip(tri, own or [dims_scale] * 3)]
                if own and set(own) != {1.0}:
                    convert(i, "size", got.get("__dims__"), cand[0], f"x {_plain(cand[1])} x {_plain(cand[2])} mm")
                if L <= 0:
                    L = cand[0]
                if W <= 0:
                    W = cand[1]
                if H <= 0:
                    H = cand[2]
        if pair_cols:
            cur = {"length_mm": L, "width_mm": W, "height_mm": H}
            for raw_h, fields in pair_cols:
                pv, own = pair_vals[raw_h][i - 1]
                if pv is None and r.get(raw_h) not in (None, "") and _cell_string(r.get(raw_h)) not in _NOTHING_WRITTEN:
                    unread["size"] = ("unreadable", r.get(raw_h))
                if pv and own and set(own) != {1.0}:
                    convert(i, "size", r.get(raw_h), round(pv[0] * own[0], 3), f"x {_plain(pv[1] * own[1])} mm")
                for field, x, f in zip(fields, pv or (), own or [pair_scale[raw_h]] * 2):
                    if cur[field] <= 0:
                        cur[field] = round(x * f, 3)
            L, W, H = cur["length_mm"], cur["width_mm"], cur["height_mm"]
        dims_estimated = L <= 0 or W <= 0 or H <= 0

        def mass(std: str, scale: float) -> Optional[float]:
            state, v, factor = _measure(got.get(std), _CELL_KG)
            if state != "ok":
                if state != "missing":
                    unread.setdefault("weight", (state, got.get(std)))
                return None
            kg = v * (factor or scale)
            if factor and factor != (scale if _header_has_weight_unit(std_to_raw[std]) else 1.0):
                convert(i, "weight", got.get(std), kg, "kg")
            return kg

        unit_w = mass("weight_kg", wt_scale)
        total_w = mass("total_weight_kg", tw_scale)
        # 件数不知道时不推另一格：单重 × ? 与 总重 ÷ ? 都是编出来的数，留 0（= 没写）
        if total_w is None and unit_w is not None and not quantity_invalid:
            total_w = unit_w * qty
        if unit_w is None and total_w is not None and not quantity_invalid:
            unit_w = total_w / qty
        unit_w = float(unit_w or 0.0)
        total_w = float(total_w or 0.0)
        # 全零占位行（无尺寸无重量）丢弃
        if L <= 0 and W <= 0 and H <= 0 and unit_w <= 0 and total_w <= 0:
            clean_stats["n_skip_zero_placeholder"] += 1
            dropped.append((i, "no_figures", name_s))
            continue

        cat_raw = got.get("category") or ""
        cat = normalize_category(cat_raw) if cat_raw else _guess_category(L, W, H, unit_w, name_s)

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
            "length_mm": L,
            "width_mm": W,
            "height_mm": H,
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
        merged_qty = merged_at.get(("quantity", row_no)) if row_no else None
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
            problem(i, who, "quantity", got.get("quantity"), "invalid_quantity",
                    f": the quantity {_cell_words(got.get('quantity'))} is not a whole number of pieces. Write the count.",
                    f"：数量 {_cell_words(got.get('quantity'))} 不是整数件数，请写实际件数。")
        elif qty_state == "missing" and "quantity" in std_to_raw:
            problem(i, who, "quantity", None, "missing_quantity",
                    " has no quantity. Write the number of pieces (1 if it is one piece), or delete the row if it is not shipped.",
                    "没有数量。请写件数（只有一件就写 1）；不发货就删掉这一行。")
        if weight_missing:
            _weight_problem(problem, i, who, unread, "weight_kg" in std_to_raw or "total_weight_kg" in std_to_raw)
        merged_total = merged_at.get(("total_weight_kg", row_no)) if row_no and got.get("weight_kg") in (None, "") else None
        if merged_total is not None:
            _where, _where_zh = _rows_text(merged_total["rows"])
            problem(i, who, "weight", merged_total["value"], "merged_total_weight",
                    f": the total weight {_cell_words(merged_total['value'])} is in one merged cell for {_where}. Write the weight of one piece in each row.",
                    f"：总重 {_cell_words(merged_total['value'])} 写在一个合并单元格里（{_where_zh}）。请每行各写单件重量。")
        if dims_estimated:
            _size_problem(problem, i, who, {"length_mm": L, "width_mm": W, "height_mm": H}, unread, colmap, std_to_raw)
        else:
            strange = _implausible(L, W, H, unit_w, thickness=thin_key)
            if strange:
                code, field, value, en, zh = strange
                problem(i, who, field, _plain(value), code, ": " + en, "：" + zh)
        for entry in problems[found_from:]:
            entry["item"] = len(out)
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
    not_used, unlabelled = _judge_dropped_rows(rows, dropped, std_to_raw, out, summary_rows, number_of, problem)
    summary_at |= unlabelled
    reading = _reading_record(headers, colmap, rows, out, problems=problems, units=units, name_from=name_from,
                              summary_rows=summary_rows, rows_not_used=not_used, kept_rows=kept_rows if row_numbers is not None else None)
    reading["assumptions"] = _assumptions(rows, out, std_to_raw, units, conversions, _height_used_as_length(colmap),
                                          [number_of(i) for i in range(1, len(rows) + 1)], summary_at)
    # every piece written in the file, counted from the cells and not from the rows that were kept: the conservation
    # check of the plan is held to this number as well
    left_out, pieces = {i for i, _why, _text in dropped}, 0
    for i, r in enumerate(_checked(rows), 1):
        state, count = _quantity_cell(r.get(std_to_raw["quantity"])) if "quantity" in std_to_raw else ("missing", 1)
        if i not in summary_at and (i not in left_out or state == "ok"):
            pieces += count
    reading["pieces_on_list"] = pieces
    _LAST_READING = reading
    return out


# a number with thousands separators only in threes ("1,500"); "1,5" is not read
_PAIR_NUM = r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_DIM_PAIR_RE = re.compile(
    r"^\s*" + _PAIR_NUM + r"\s*" + _CELL_UNIT + r"?\s*[x×*✕]\s*" + _PAIR_NUM + r"\s*" + _CELL_UNIT + r"?\s*$", re.I
)


def _parse_dim_pair(v: Any) -> Optional[Tuple[float, float]]:
    """"1500 x 4200" / "1,500 x 4,200" -> (1500, 4200). A triple is not a pair (the triple reader handles it)."""
    if v is None or isinstance(v, (int, float)):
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


#: header detection looks this far down the sheet, and only when row 1 is not a header (see _choose_header_row)
HEADER_SCAN_ROWS = 15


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


def _choose_header_row(data: Sequence[Sequence[Any]]) -> int:
    """Index of the header row. Row 1 stays the header unless it maps fewer than two of the required fields (a title
    block, "Prepared by ...", a blank line); then the row of the first 15 that maps the most wins, earliest on a tie,
    and only if it maps at least two. So every sheet whose first row is a header reads exactly as before."""
    if not data or len(_required_groups(data[0])) >= 2:
        return 0
    best, best_n = 0, 1
    for idx, row in enumerate(data[:HEADER_SCAN_ROWS]):
        n = len(_required_groups(row))
        if n > best_n:
            best, best_n = idx, n
    return best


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


def _compose_header(parent: str, child: str) -> str:
    """One label from a two-row header: "Dimensions (mm)" over "L" -> "L (mm)"; "Weight (kg)" over "Total" ->
    "Weight (kg) Total". The first spelling that maps to a field wins; otherwise the child's own text."""
    if not child:
        return parent
    if not parent:
        return child
    unit = re.search(r"\([^)]*\)|\[[^\]]*\]", parent)
    group_of_dims = "__dims__" in build_column_map([parent]).values()
    if group_of_dims and child.strip(". ").lower() in ("d", "t"):
        child = "Depth"  # "D" / "T" under "Dimensions" is the depth / thickness, not a diameter
    cands = []
    if unit and not re.search(r"[(\[]", child):
        cands.append(f"{child} {unit.group(0)}")
    cands.append(child)
    if not group_of_dims:  # under a group of dimensions one column is one dimension, never all three
        cands.append(f"{parent} {child}")
    for cand in cands:
        if build_column_map([cand]) or (_schedule_word_field(cand) or ("",))[0] == THIRD_DIM:
            return cand
    return child


def _two_row_header(ranges: Sequence[Tuple[int, int, int, int]], data: Sequence[Sequence[Any]], h: int,
                    first_row: int) -> Optional[List[str]]:
    """Merged header cells: a group label merged across columns ("Dimensions (mm)" over L / W / D) with the labels
    in the row below, and single labels merged down both rows. Returns the composed headers, or None when the row
    below the header is not a sub-header (it holds a number, fewer than two labels, or no label sits under a merged
    group). Merged ranges are read from the sheet itself, so a blank header cell that is not merged takes no label."""
    if h + 1 >= len(data):
        return None
    head, sub = list(data[h]), list(data[h + 1])
    width = max(len(head), len(sub))
    head += [None] * (width - len(head))
    sub += [None] * (width - len(sub))
    labels = [c for c in sub if c not in (None, "") and str(c).strip()]
    if len(labels) < 2 or any(_is_number_cell(c) for c in labels):
        return None
    if not any((head[j] in (None, "") or not str(head[j]).strip()) and sub[j] not in (None, "") for j in range(width)):
        return None
    header_row = first_row + h
    parent = [str(c).strip() if c not in (None, "") else "" for c in head]
    merged_any = False
    for min_col, min_row, max_col, max_row in ranges:
        if min_row <= header_row <= max_row and max_col > min_col:
            label = parent[min_col - 1] if min_col - 1 < width else ""
            for col in range(min_col, min(max_col, width) + 1):
                parent[col - 1] = label
            merged_any = True
        elif min_row == header_row and max_row >= header_row + 1:
            merged_any = True
    if not merged_any:
        return None
    child = [str(c).strip() if c not in (None, "") else "" for c in sub]
    return [_compose_header(p, c) for p, c in zip(parent, child)]


_UNIT_WORD_RE = re.compile(r"\(?(?:mm|cm|m|kgs?|t|tons?|tonnes?|lbs?|in|ft|毫米|厘米|米|公斤|千克|吨|nos?|pcs?|ea|件|块)\.?\)?", re.I)


def _unit_row_header(data: Sequence[Sequence[Any]], h: int, headers: Sequence[str]) -> Optional[List[str]]:
    """A row of units under the header ("mm", "mm", "kg") belongs to the header: "W" over "mm" -> "W (mm)"."""
    if h + 1 >= len(data):
        return None
    cells = {j: str(c).strip() for j, c in enumerate(data[h + 1]) if c not in (None, "") and str(c).strip()}
    if len(cells) < 2 or not all(_UNIT_WORD_RE.fullmatch(c) for c in cells.values()):
        return None
    return [f"{text} ({cells[j].strip('().')})" if j in cells and text and not re.search(r"[(\[]", text)
            and re.fullmatch(r"\(?(?:mm|cm|m|kgs?|t|tons?|tonnes?|lbs?|in|ft|毫米|厘米|米|公斤|千克|吨)\.?\)?", cells[j], re.I) else text
            for j, text in enumerate(headers)]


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


def _named_columns(headers: Sequence[str], data: Sequence[Sequence[Any]]) -> List[str]:
    """A column that holds data under an empty header, or under a header another column has already, gets a name that
    says where it is. Both were lost without a word: the rows are dicts, and the last column of a name won."""
    used: set = set()
    for r in _checked(data):
        if r:
            used.update(j for j, c in enumerate(r) if c not in (None, "") and (not isinstance(c, str) or c.strip()))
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


def _decode_table(raw: bytes, encoding: str) -> Tuple[Optional[str], str]:
    """(the text of a CSV file, the encoding used). UTF-8 first; then GB18030, what a Chinese Excel writes for "CSV";
    a file whose bytes above 127 always stand alone is Western text ("Façade"), which GB18030 would turn into rare
    Chinese characters."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    try:
        return raw.decode(encoding), encoding
    except (UnicodeDecodeError, UnicodeError):
        pass
    order = ("gb18030", "cp1252") if re.search(rb"[\x80-\xff]{2}", raw) else ("cp1252", "gb18030")
    for name in order:
        try:
            return raw.decode(name), name
        except UnicodeDecodeError:
            continue
    return None, ""


def _file_problem(code: str, en: str, zh: str) -> Dict[str, Any]:
    entry = {"row": None, "mark": "", "field": "file", "value": None, "code": code, "item": None, "text": en, "text_zh": zh}
    return {**_reading_record([], {}, [], [], problems=[]), "problems": [{**entry, "rows": []}], "problems_by_row": [entry], "pieces_on_list": 0}


def load_csv(path: PathLike, encoding: str = "utf-8-sig") -> List[Dict[str, Any]]:
    global _LAST_READING, _LAST_CLEAN_STATS
    path = Path(path)
    text, used = _decode_table(path.read_bytes(), encoding)
    if text is None:
        _LAST_CLEAN_STATS = {}
        _LAST_READING = _file_problem("file_unreadable", "The file cannot be read as text. Open it in Excel, choose Save as, Excel workbook (.xlsx), and use that file.",
                                      "这个文件读不出文字。请在 Excel 里打开，另存为 .xlsx 再用。")
        return []
    with io.StringIO(text, newline="") as f:
        sample = f.read(8192)
        f.seek(0)
        # Prefer explicit delimiter counts (Sniffer often fails on short EU files)
        delim = ","
        for candidate in (";", "\t", ","):
            if sample.count(candidate) >= 2:
                # header line vote
                first = sample.splitlines()[0] if sample else ""
                if first.count(candidate) >= 2:
                    delim = candidate
                    break
        else:
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
                delim = dialect.delimiter
            except csv.Error:
                delim = ","
        first = next(csv.reader(io.StringIO(sample), delimiter=delim), [])
        if first and len(_required_groups(first)) < 2:
            # row 1 is not a header (a title line): pick the header the way load_xlsx does
            records = list(csv.reader(f, delimiter=delim))
            h = _choose_header_row(records)
            headers = [str(c or "").strip() for c in (records[h] if records else [])]
            rows, numbers = [], []
            for k, rec in enumerate(records[h + 1:]):
                if not rec:
                    continue
                d: Dict[Any, Any] = {headers[i]: (rec[i] if i < len(rec) else None) for i in range(len(headers))}
                rows.append(d)
                numbers.append(h + 2 + k)
            out = rows_to_ir(rows, headers=headers, source="csv", source_path=str(path), row_numbers=numbers)
            _LAST_READING.update({"header_row": h + 1, "header_detected": h > 0, "header_rows": [h + 1]})
            _note_encoding(used)
            return out
        reader = csv.DictReader(f, delimiter=delim)
        rows, numbers = [], []
        for r in reader:
            rows.append(dict(r))
            numbers.append(reader.line_num)
        headers = list(reader.fieldnames or [])
    out = rows_to_ir(rows, headers=headers, source="csv", source_path=str(path), row_numbers=numbers)
    _LAST_READING.update({"header_row": 1, "header_detected": False, "header_rows": [1]})
    _note_encoding(used)
    return out


def _note_encoding(used: str) -> None:
    if used not in ("gb18030", "cp1252"):
        return
    what = "Chinese (GB18030)" if used == "gb18030" else "Western (Windows-1252)"
    _LAST_READING["assumptions"] = [*_LAST_READING.get("assumptions", []), _assumption(
        f"encoding_{used}", [], f"The file is not in UTF-8. It was read as {what} text. Check that the marks and headers look right.",
        f"文件不是 UTF-8 编码，按{'中文 GB18030' if used == 'gb18030' else '西文 Windows-1252'} 读取。请看一下编号和表头是否正常。")]


_MERGE_RE = re.compile(rb"<(?:\w+:)?mergeCell\b[^>]*?\bref=[\"']([A-Z]{1,3}[0-9]{1,7}):([A-Z]{1,3}[0-9]{1,7})[\"']")


def _merged_ranges(ws: Any) -> List[Tuple[int, int, int, int]]:
    """(min_col, min_row, max_col, max_row) of the merged cells, from the sheet's own XML: the read-only reader, used
    because it stays fast and can be stopped, does not know them."""
    from openpyxl.utils.cell import range_boundaries

    from packing_assistant.runtime.cancel import check as cancel_check

    found: List[Tuple[int, int, int, int]] = []
    with ws.parent._archive.open(ws._worksheet_path) as f:
        rest = b""
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            cancel_check()
            text, end = rest + chunk, 0
            for m in _MERGE_RE.finditer(text):
                found.append(range_boundaries(f"{m.group(1).decode()}:{m.group(2).decode()}"))
                end = m.end()
            rest = text[max(end, len(text) - 512):]
    return found


def _fill_merged(data: List[Any], ranges: Sequence[Tuple[int, int, int, int]], headers: Sequence[str],
                 start: int) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Merged data cells: Excel keeps the value in the first cell only, so the other rows looked empty and were lost.
    A mark, a size or a weight counts for every row of the merged range and is filled in; a size also across the size
    columns. A quantity or a total weight merged over several rows may be the total of the rows or
    the figure of each: that is returned as a question. Returns (assumptions, merged figures to ask about)."""
    colmap = build_column_map(headers)
    std = [colmap.get(h, "") if h else "" for h in headers]

    def kind(j: int) -> str:
        s = std[j] if j < len(std) else ""
        if s in ("id", "name", "part_no", "spec", "category"):
            return "mark"
        if s in _SIZE_KEYS or s == "__dims__" or s.startswith(PAIR_PREFIX):
            return "size"
        return {"weight_kg": "weight", "quantity": "quantity", "total_weight_kg": "total weight"}.get(s, "")

    def written(v: Any) -> bool:
        return v not in (None, "") and bool(str(v).strip())

    own = {}            # rows that have a cell of their own (before filling): the rest is only a tall merged row
    for _c1, r1, _c2, r2 in ranges:
        for r in range(r1 - 1, min(r2, len(data))):
            # a subtotal inside the merged range is no panel either
            own.setdefault(r, any(written(v) for v in data[r]) and not any(_reads_as_total(v) for v in data[r]))
    filled: Dict[str, set] = {}
    asks: List[Dict[str, Any]] = []
    values = {(c1, r1): data[r1 - 1][c1 - 1] for c1, r1, _c2, _r2 in ranges if start < r1 <= len(data) and c1 <= len(data[r1 - 1])}
    for c1, r1, c2, r2 in ranges:
        value, what = values.get((c1, r1)), kind(c1 - 1)
        if not written(value) or not what:
            continue
        kinds = {kind(j) for j in range(c1 - 1, c2)} - {""}
        if len(kinds) > 1 and "mark" in kinds:
            continue            # a heading merged over the whole table
        rows = [r1 - 1] + [r for r in range(r1, min(r2, len(data))) if own.get(r)]
        if what in ("quantity", "total weight"):
            if len(rows) > 1:
                asks.append({"column": "quantity" if what == "quantity" else "total_weight_kg", "rows": [r + 1 for r in rows], "value": value})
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


#: the other sheets of the program's own "materials" workbook (test/benchmarks/excel): not a second panel list
_WORKBOOK_SHEETS = {"boxes", "container", "containers"}


def load_xlsx(path: PathLike, sheet: Optional[str] = None) -> List[Dict[str, Any]]:
    """One sheet of the workbook: the one the caller names, else "materials", else the sheet that was open when the file
    was saved, else - when that one is a cover - the only sheet that looks like a panel list. The other sheets are
    named in last_reading()["sheets_not_read"]; two lists in one workbook are a problem a person decides."""
    import openpyxl

    from packing_assistant.runtime.cancel import check as cancel_check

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
        if named is None and not looks[ws.title][0] and lists:
            ws = next(x for x in sheets if x.title == lists[0])
        title = ws.title
        ranges = _merged_ranges(ws)
        hidden = {x.title for x in sheets if getattr(x, "sheet_state", "visible") != "visible"}
    finally:
        wb.close()
    data = contents[title]
    # iter_rows() starts at sheet row 1 and pads the empty rows above the first used one, so data[k] is sheet row
    # k + 1. ws.min_row is the first *used* row: taking it as the offset put every recorded row number (and the
    # merged-header lookup) off by the number of blank rows above the table.
    first_row = 1
    h = _choose_header_row(data) if data else 0
    composed = _two_row_header(ranges, data, h, first_row) if data else None
    headers = composed if composed is not None else [str(c or "").strip() for c in data[h]] if data else []
    with_units = _unit_row_header(data, h, headers) if composed is None else None
    second = composed is not None or with_units is not None
    start = h + (2 if second else 1)
    headers = _named_columns(with_units or headers, data[start:])
    filled, merged = _fill_merged(data, ranges, headers, start)
    rows: List[Dict[str, Any]] = []
    numbers: List[int] = []
    other_types: List[Dict[str, Any]] = []
    for k, row in enumerate(data[start:]):
        if not k % 256:
            cancel_check()
        # an empty row is an empty dict: a sheet can have a million of them
        d = {headers[i]: (row[i] if i < len(row) else None) for i in range(len(headers))} if row else {}
        # skip full_flow non-material
        rt = d.get("row_type")
        if rt and str(rt) not in ("material", "materials", ""):
            other_types.append({"row": first_row + start + k, "mark": str(d.get("id") or d.get("name") or ""),
                                "why": f"row_type is {_cell_words(rt)}", "why_zh": f"row_type 是 {_cell_words(rt)}"})
            continue
        rows.append(d)
        numbers.append(first_row + start + k)
    out = rows_to_ir(rows, headers=headers, source="xlsx", source_path=str(path), row_numbers=numbers, merged_cells=merged)
    _LAST_READING.update({"sheet": title, "header_row": first_row + h, "header_detected": h > 0,
                          "header_rows": [first_row + h, first_row + h + 1] if second else [first_row + h],
                          "sheets_not_read": [{"name": t, "rows": n, "looks_like_list": listed and (t in lists or t == title)}
                                              for t, (listed, n) in looks.items() if t != title and n]})
    if not _LAST_READING.get("rows_not_used"):
        _LAST_READING["rows_not_used"] = []
    _LAST_READING["rows_not_used"] = sorted([*_LAST_READING["rows_not_used"], *other_types], key=lambda x: x["row"] or 0)
    notes = list(filled)
    if named is None and title != opened:
        notes.append(_assumption("sheet_chosen", [], f"The sheet {_cell_words(opened)} is not a panel list, so the sheet {_cell_words(title)} was read.",
                                 f"工作表 {_cell_words(opened)} 不是板块清单，读的是 {_cell_words(title)}。"))
    _LAST_READING["assumptions"] = notes + list(_LAST_READING.get("assumptions") or [])
    if named is None and len(lists) > 1:
        names = [f"{_cell_words(t)} ({looks[t][1]} rows{', hidden' if t in hidden else ''})" for t in lists]
        names_zh = [f"{_cell_words(t)}（{looks[t][1]} 行{'，隐藏' if t in hidden else ''}）" for t in lists]
        entry = {"row": None, "mark": "", "field": "sheet", "value": ", ".join(lists), "code": "several_lists", "item": None,
                 "text": f"{len(lists)} sheets look like a panel list: {', '.join(names)}. The program reads one sheet. Put all panels on one sheet, or save "
                         "the sheet you want as a file of its own.",
                 "text_zh": f"有 {len(lists)} 个工作表都像板块清单：{'、'.join(names_zh)}。程序只读一个工作表。请把板块合到一个工作表，或把要用的那个另存为单独的文件。"}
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
