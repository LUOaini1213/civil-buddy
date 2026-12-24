"""A linked run (tender + panel list) written for the person who asked: one line with the result, what was read from the
list, one row per tender clause, what changed. In English and in Chinese, from the same record.

The link record (tender_packing_link.py) stays the source: nothing is calculated here but the sum "container tare + cargo"
the link itself uses. The English statements are the record's own sentences. The Chinese ones are written here from the
record's kind, status and figures; a kind this file does not know is shown with the English sentence, never dropped.

Fields other parts add over time (sheet, rows_not_used, assumptions, problems, packaging_model, search ...) are read with
``.get``: an absent one shows nothing."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

LANGS = ("en", "zh")
WORD_FILES = {"en": "logistics-reply.docx", "zh": "logistics-reply.zh.docx"}
#: most rows of one kind named on the page; the rest is counted, not hidden
MAX_NAMED = 30

STATUS = {
    "en": {"covered": "covered", "partial": "partly covered", "gap": "not met", "human_required": "needs a person", "stale": "check again"},
    "zh": {"covered": "已满足", "partial": "部分满足", "gap": "不满足", "human_required": "要由人来定", "stale": "要重新核对"},
}
_TITLE = {
    "en": {"container_type": "Container type", "containers_used": "Number of containers", "gross_mass": "Mass of each loaded container",
           "per_package_limit": "Mass of each stillage, crate or lift", "securing": "Lashing", "handling": "Packing and handling",
           "crate_structure": "Crate or frame strength", "delivery_sequence": "Delivery order", "site_access": "Site access and delivery hours",
           "storage": "Storage on or near the site",
           "logistics_plan_submission": "Logistics plan to submit", "unplaced": "Clause the program could not place"},
    "zh": {"container_type": "柜型", "containers_used": "柜数", "gross_mass": "每柜总重", "per_package_limit": "单个架、箱或单次吊装的重量",
           "securing": "绑扎", "handling": "包装和搬运", "crate_structure": "箱架强度", "delivery_sequence": "到货顺序",
           "site_access": "进场条件和送货时间", "storage": "现场或场外堆放", "logistics_plan_submission": "要提交的物流方案", "unplaced": "程序没能归类的条款"},
}
_OWNER_ZH = {"logistics": "物流", "packing designer": "包装设计", "competent person (lashing)": "有资格的绑扎人员", "project manager": "项目经理"}
_ASKS_ZH = {"A-frame stillages": "A 字架", "steel stillages": "钢架", "upright transport": "竖直运输", "no stacking": "不得叠放",
            "face protection": "玻璃面保护", "fragile handling": "易碎品搬运", "weather protection": "防雨防潮", "fumigation": "熏蒸",
            "ISPM 15 treatment of timber packaging": "木包装按 ISPM 15 处理",
            "steel racks": "钢架", "laid flat": "平放", "not laid flat": "不得平放", "no upright transport": "不得竖直运输",
            "stacking rules": "叠放要求", "protective film": "贴保护膜", "padding / edge protection": "垫条或护角", "protection": "防护",
            "no A-frame stillages": "不得使用 A 字架", "stillages": "专用架", "A-frames": "A 字架", "steel frames": "钢架", "racks": "架子"}
_NOUN_ZH = {"stillage": "架", "A-frame": " A 字架", "frame": "架", "rack": "架", "crate": "箱", "lift": "吊次", "panel": "板块", "piece": "单件", "package": "包装件", "pallet": "托盘",
            "cage": "笼架", "trolley": "推车"}
_FIELD = {
    "en": {"name": "panel name or mark", "id": "panel mark", "quantity": "quantity", "weight_kg": "weight", "total_weight_kg": "total weight",
           "length_mm": "length", "width_mm": "width", "height_mm": "thickness"},
    "zh": {"name": "名称或编号", "id": "编号", "quantity": "数量", "weight_kg": "重量", "total_weight_kg": "总重", "length_mm": "长",
           "width_mm": "宽", "height_mm": "高或厚", "weight": "重量", "length": "长", "width": "宽", "height": "高或厚",
           "thickness": "厚", "size": "尺寸", "unit": "单位", "mark": "编号", "file": "文件"},
}
_REASON_ZH = {
    "missing_weight": "没有可用的重量：补上单件重量（kg 或 t）",
    "source_weight_mismatch": "总重和“单重 × 数量”对不上：核对后改成一致",
    "missing_dimensions": "尺寸不全：补上长、宽、厚（mm）",
    "invalid_quantity": "数量不是整数件数：改成实际件数",
    "packaging_not_cargo": "这一行像是架子或运输工具，不是板块：不装柜就从清单里删掉",
    "oversize_for_container": "放不进这个柜型：换柜型，或者用框架柜、平板柜，或拆开后写新尺寸",
    "physical_split_not_authorized": "单件太重，程序自带的箱架装不下：要由人设计包装",
    "piece_too_heavy_for_container": "单件太重，一个柜装不下：请问货代能不能用框架柜或散杂货，或者写出实际分开的件",
    "panel_too_high_to_stand": "竖起来太高，进不了柜门：换柜型，或者请人书面确认能不能换放法",
    "panel_too_long_in_frame": "加上架子太长，放不进这个柜型：换长一点的柜，或者用框架柜",
    "crate_too_large_for_door": "装箱以后进不了柜门：换高一点的柜型，或者写出实际包装的尺寸",
}
_ASSUME_ZH = {
    "quantity_column_missing": "清单没有数量列，每一行按 1 件计算",
    "merged_cells_filled": "合并的单元格按左上角的值填到了每一行",
    "cell_unit_converted": "单元格里写了单位，已经换算成 kg 或 mm",
    "height_used_as_length": "清单只有宽、高、厚：把“高”当作长，把“厚”当作厚度",
    "encoding_gb18030": "这份 CSV 是中文 Windows 编码，已按 GB18030 读取；请看一眼板号有没有乱码",
}
_NO_PLAN = {
    "no_materials": ("No panel rows were read from the list.", "清单里没有读到板块。"),
    "container_type_undecided": ("The container type is not decided.", "柜型还没有定。"),
    "missing_weight": ("Rows of the list have no usable weight.", "清单里有几行没有可用的重量。"),
    "source_weight_mismatch": ("In some rows the total weight does not match weight times quantity.", "有几行的总重和单重乘数量对不上。"),
    "missing_dimensions": ("Rows of the list have no usable size.", "清单里有几行尺寸不全。"),
    "invalid_quantity": ("Rows of the list have no usable quantity.", "清单里有几行数量不能用。"),
    "packaging_not_cargo": ("Rows of the list look like packing equipment, not panels.", "清单里有几行像是架子，不是板块。"),
    "oversize_for_container": ("Some panels do not go into this container type.", "有的板块放不进这个柜型。"),
    "physical_split_not_authorized": ("Some panels are too heavy for the program's own crates.", "有的板块太重，程序自带的箱架装不下。"),
    "piece_too_heavy_for_container": ("Some pieces are too heavy for one container.", "有的单件太重，一个柜装不下。"),
    "panel_too_high_to_stand": ("Some panels are too high to stand upright in this container type.", "有的板块竖起来太高，进不了这个柜型。"),
    "panel_too_long_in_frame": ("Some panels are too long for this container type.", "有的板块太长，放不进这个柜型。"),
    "crate_too_large_for_door": ("Some pieces do not go through the door of this container type in their crate.", "有的货装箱以后进不了这种柜的门。"),
    "unknown_container_type": ("The program cannot plan this container type.", "程序不会排这种柜型。"),
    "cargo_not_conserved": ("The crates did not hold exactly what is on the list, so the plan was thrown away.", "箱子里的货和清单对不上，这次排柜作废。"),
    "no_boxes": ("The program could not make crates from these rows.", "程序没能把这些行装成箱。"),
}


def no_plan_reason(error: Any, lang: str = "en", *, rows: int = 0) -> str:
    """Why there is no plan, in words, for the planner's code. A code without words of its own that names rows to
    correct (the reader has many) says that there is something to correct."""
    words = _NO_PLAN.get(str(error or ""))
    if words is None:
        words = (("The list has something to correct first.", "清单里有要先改的地方。") if rows else
                 ("The program could not make a plan.", "程序没能排柜。"))
    return words[0 if lang == "en" else 1]


COLUMNS_NEEDED = ("The list needs a panel mark or name, a quantity, the weight of one piece, and length, width and thickness.",
                  "清单要有这几列：编号或名称、数量、单件重量、长、宽、厚（或者宽、高、厚）。")
_CJK = re.compile(r"[\u3400-\u9fff]")


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def fmt(value: Any) -> str:
    """12863.96 -> "12,864"; below 100 one decimal stays (8.2 kg must not read as 8 kg)."""
    number = _num(value)
    if number is None:
        return str(value)
    if number != int(number) and abs(number) < 100:
        return f"{number:,.1f}"
    return f"{round(number):,}"


def _exact(value: Any) -> str:
    number = _num(value)
    if number is None:
        return str(value)
    return f"{int(number):,}" if number == int(number) else f"{number:,.1f}".rstrip("0").rstrip(".")


def _plural(n: Any, one: str, many: str = "") -> str:
    return f"{fmt(n)} {one if _num(n) == 1 else many or one + 's'}"


def _dicts(value: Any) -> List[Dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, (list, tuple)) else []


def clause_text(s: Dict[str, Any], record: Dict[str, Any]) -> str:
    """The words of the clause a statement answers. Found by the clause's own fingerprint: two sections can both have a
    clause 1.2, and looked up by number a row about site hours showed the words of the container clause."""
    clauses = _dicts(record.get("clauses"))
    for key, mine in (("sha256", s.get("clause_sha256")), ("clause", s.get("clause"))):
        found = next((str(c.get("text") or "") for c in clauses if mine and c.get(key) == mine), "")
        if found:
            return found
    return ""


#: what may be the number a clause begins with: "5.2", "5.2(a)", "C2.3", "3.", "(b)", "（一）", "一、", "第五条", or the first cell of a row
_NUMBER_RE = re.compile(r"\s*(?:(?:Clause|Section|Part\s+\w+)\s+)*(第[一二三四五六七八九十百零\d.]+[章条]|[（(][0-9A-Za-z一二三四五六七八九十]{1,5}[)）]|[①-⑳]|"
                        r"[A-Z]{0,2}\d+(?:[./-]\d+)*|[一二三四五六七八九十]{1,3}(?=\s*、)|[a-z]{1,4}(?=[)）.]))")


def _own_words(text: str, ident: Any = "") -> str:
    """A clause without its table bars and without its own number, which is ``ident`` in the record. Only that number goes: "B2 loading
    bay", "L3 deliveries only" and "1.6 吨是 ..." begin with words of the tender, and a reply without "L3" promises night work on every floor."""
    text = re.sub(r"\s*\|\s*", " | ", re.sub(r"\s+", " ", str(text or ""))).strip(" |#")
    # a paragraph without a number is named by its first words: they are no number either
    known = re.sub(r"(?i)(?<![a-z])(?:item|row|clause|section|part|page)(?![a-z])", ";", re.split(r'["“]', str(ident or ""))[0])
    known = re.sub(r"[\s、]", "", known).replace("（", "(").replace("）", ")")
    while known:
        found = _NUMBER_RE.match(text)
        if not found:
            break
        mark = re.sub(r"[\s、]", "", found.group(1)).replace("（", "(").replace("）", ")")
        # "(a)" in "5.2(a)", "a" of "a)" too, "5.2" in "5.2(a)" and not in "15.2"
        at = re.search((r"" if mark[0] == "(" else r"(?<![0-9A-Za-z.])") + re.escape(mark) + r"(?![0-9A-Za-z]|\.\d)", known)
        if not at:
            break
        text, known = re.sub(r"^[\s:：.、)）|]+", "", text[found.end():]), known[at.end():]
    return text.strip()


def _figure_in(place: Dict[str, Any]) -> Any:
    """A test for the sentence of a clause that holds the figure a line is about: its limit or its number of panels."""
    from packing_assistant.tender_packing_link import _mass_figures, _names_container, most_panels

    limits = [x for x in (_num(v) for v in (place.get("limit_kg") if isinstance(place.get("limit_kg"), list) else [place.get("limit_kg"), place.get("vehicle_limit_kg")])) if x]
    most, typed = _num(place.get("max_panels")), place.get("clause_names") or place.get("container_type")

    def holds(sentence: str) -> bool:
        return bool(limits and any(abs(kg - x) < 1 for kg, _, _ in _mass_figures(sentence) for x in limits) or (most and most_panels(sentence) == int(most))
                    or (typed and not limits and not most and _names_container(sentence)))
    return holds


def _excerpt(text: str, limit: int, places: Sequence[Dict[str, Any]]) -> str:
    """A clause that is too long to quote whole: the sentences that hold the figures come first, "..." stands for the rest. Cut at the end, the
    quote of a long clause about stillages held everything but its 1,000 kg."""
    from packing_assistant.tender_packing_link import _SENTENCE_RE

    if len(text) <= limit:
        return text
    sentences, at = [], 0
    for cut in [*_SENTENCE_RE.finditer(text), None]:
        end = len(text) if cut is None else cut.start() + (1 if text[cut.start():cut.start() + 1] == "." else 0)      # the full stop is the sentence's
        if text[at:end].strip():
            sentences.append(text[at:end].strip())
        at = cut.end() if cut else end
    tests = [_figure_in(p) for p in places]
    keep = [i for i, sentence in enumerate(sentences) if any(test(sentence) for test in tests)]
    if not keep:
        return _short(text, limit)
    out, last = "", -1
    for i in keep:
        more = ("... " if i > last + 1 else "") + _short(sentences[i], limit)
        if out and len(out) + len(more) + 1 > limit:
            break
        out, last = f"{out} {more}".strip(), i
    return out + (" ..." if last < len(sentences) - 1 and not out.endswith("...") else "")


def _short(text: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text if text is not None else "")).strip()
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def clause_name(statement: Dict[str, Any], lang: str) -> str:
    """"Clause 4.9" / "第 4.9 条"; an unnumbered place is named as the record names it."""
    clause = str(statement.get("clause") or "")
    cite = str(statement.get("cite") or (f"Clause {clause}" if clause else ""))
    if lang == "en":
        return cite or "no clause"
    if not clause:
        return "没有对应条款"
    line = re.fullmatch(r"line (\d+)(?: of (.+))?", clause)
    if line:
        return f"{line.group(2) or '招标文件'} 第 {line.group(1)} 行"
    if cite == f"Clause {clause}" and re.fullmatch(r"[0-9][0-9A-Za-z.()（）]*", clause):
        return f"第 {clause} 条"
    said = re.fullmatch(r'the paragraph "(.+)"', cite)
    if said:
        return f"“{said.group(1)}”这一段"
    table = re.fullmatch(r"the table under ['\"](.+)['\"], row (.+)", cite)
    if table:
        return f"“{table.group(1)}”下面的表格，第 {table.group(2)} 行"
    row = re.fullmatch(r"(.+?),? row (\S+)", cite)
    if row:
        return f"{row.group(1)} 第 {row.group(2)} 行"
    return re.sub(r"^Clause\s+", "条款 ", cite)


# ---------------------------------------------------------------------------------------------------------
# what was read from the list

def _reading(record: Dict[str, Any], plan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    parse = (plan or {}).get("parse") or {}
    out = dict(parse.get("reading") or {})
    out.update({k: v for k, v in (record.get("panel_list_reading") or {}).items() if v not in (None, [], "")})
    if out.get("rows_used") is None:
        out["rows_used"] = (parse.get("stats") or {}).get("n_rows") or (plan or {}).get("n_materials") or (plan or {}).get("n_rows")
    kept = (record.get("plan") or {}).get("conservation") or (plan or {}).get("conservation") or {}
    for key, source in (("pieces", "pieces_in"), ("total_kg", "kg_in")):
        if out.get(key) is None:
            out[key] = kept.get(source)
    return out


def _problem_rows(record: Dict[str, Any], reading: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Rows that block the plan: contract 1's ``problems``, and the planner's own questions for rows not named there.
    One problem may stand for many rows (``rows``)."""
    out = [dict(p) for p in _dicts(reading.get("problems"))]
    seen = {(str(p.get("row")), str(p.get("mark"))) for p in out}
    named = {str(n) for p in out for n in [p.get("row"), *(p.get("rows") if isinstance(p.get("rows"), list) else [])] if n}
    whole = any(not p.get("row") for p in out)
    for r in _dicts((record.get("plan_refusal") or {}).get("needs_human")):
        mark = r.get("id") or r.get("name") or ""
        if (str(r.get("sheet_row")), str(mark)) in seen or str(r.get("sheet_row")) in named or (whole and not r.get("sheet_row")):
            continue
        reason = str(r.get("reason") or "")
        missing = r.get("missing") if isinstance(r.get("missing"), list) else []
        out.append({"row": r.get("sheet_row"), "mark": mark, "reason": reason, "field": ", ".join(str(m) for m in missing),
                    "value": r.get("raw"), "text": r.get("ask") or reason, "names_rows": bool(r.get("ids"))})
    return out


def _where(row: Any, mark: Any, lang: str) -> str:
    mark = _short(mark, 60)
    if row in (None, ""):
        return mark
    return (f"Row {row}" + (f" ({mark})" if mark else "")) if lang == "en" else (f"第 {row} 行" + (f"（{mark}）" if mark else ""))


def _field_words(field: Any, lang: str) -> str:
    names = [f.strip() for f in re.split(r"[,/;]", str(field or "")) if f.strip()]
    joiner = ", " if lang == "en" else "、"
    return joiner.join(_FIELD[lang].get(n, n) for n in names)


def _problem_text(p: Dict[str, Any], lang: str) -> str:
    text = _short(p.get("text"), 500)
    if lang == "zh" and p.get("text_zh"):
        return _short(p["text_zh"], 500)
    if p.get("names_rows"):         # one sentence for several rows, with every row and its figure in it
        return text if lang == "en" else f"{_REASON_ZH.get(str(p.get('reason')), '有问题')}。英文原文：{text}"
    where = _where(p.get("row"), p.get("mark"), lang)
    if lang == "en":
        # the reader's sentence often names the row itself
        return text if not where or text.lower().startswith(("row ", str(p.get("mark") or "\0").lower())) else f"{where}: {text}"
    if _CJK.search(text):
        return f"{where}：{text}" if where and not text.startswith("第") else text
    reason = str(p.get("reason") or "")
    fields = _field_words(p.get("field"), "zh")
    if reason in _REASON_ZH:
        what = _REASON_ZH[reason]
        if reason == "missing_dimensions" and fields:
            what = f"缺{fields}：补上数值（mm）"
    elif fields:
        value = p.get("value")
        what = (f"{fields}写的是“{_short(value, 40)}”，程序不能用：请改成数字" if value not in (None, "") else f"缺{fields}：请补上")
    else:
        what = f"有问题，英文原文：{text}"
    return f"{where}：{what}" if where else what


def _grouped(problems: Sequence[Dict[str, Any]], lang: str) -> List[str]:
    """One line per different problem: a wall of the same sentence (one per row) is said once, with its rows."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for p in problems:
        bare = _short(re.sub(r"(?i)\brow \d+( \([^)]*\))?", "", str(p.get("text") or "")), 400)
        groups.setdefault(f"{p.get('reason')}|{p.get('field')}|{bare}", []).append(p)
    out = []
    for items in groups.values():
        if len(items) < 4:
            out += [_problem_text(p, lang) for p in items]
            continue
        named = [_where(p.get("row"), p.get("mark"), lang) for p in items]
        shown = [n for n in named if n][:8]
        more = len(items) - len(shown)
        bare = {**items[0], "row": None, "mark": None}
        if lang == "en":
            what = re.sub(r"(?i)^row \d+( \([^)]*\))?:?\s*", "", _short(items[0].get("text"), 400))
            out.append(f"{len(items)} rows: {what[:1].upper() + what[1:]} Rows: {', '.join(shown)}" + (f" and {more} more." if more else "."))
        else:
            out.append(f"{len(items)} 行{_problem_text(bare, lang)}。行：{'、'.join(shown)}" + (f"，还有 {more} 行。" if more else "。"))
    return out


def _capped(items: List[str], lang: str) -> List[str]:
    if len(items) <= MAX_NAMED:
        return items
    more = len(items) - MAX_NAMED
    return items[:MAX_NAMED] + [f"... and {more} more" if lang == "en" else f"……还有 {more} 条"]


def _units(reading: Dict[str, Any], lang: str) -> List[str]:
    out = []
    for u in _dicts(reading.get("units") or reading.get("unit_conversions")):
        factor = _num(u.get("to_mm", u.get("to_kg")))
        if factor in (None, 1.0):
            continue
        unit, col = ("mm" if "to_mm" in u else "kg"), _short(u.get("column"), 40)
        out.append(f"Column {col} was converted to {unit} (x {factor:g})" if lang == "en" else f"“{col}”列换算成 {unit}（× {factor:g}）")
    return out


def sample_lines(record: Dict[str, Any], lang: str) -> List[str]:
    """"CW-01: 8 pieces, 3,900 x 1,500 x 200 mm, 412.5 kg each": a few rows as the program read them, to hold against the file."""
    out = []
    for r in _dicts(record.get("panel_list_sample")):
        size = " x ".join(_exact(x) for x in r.get("size_mm") or [])
        mark, row = _short(r.get("mark"), 40), r.get("row")
        if lang == "en":
            out.append(f"{mark}{f' (row {row})' if row else ''}: {_plural(r.get('quantity'), 'piece')}, {size} mm, {_exact(r.get('weight_kg'))} kg each")
        else:
            out.append(f"{mark}{f'（第 {row} 行）' if row else ''}：{_exact(r.get('quantity'))} 件，{size} mm，每件 {_exact(r.get('weight_kg'))} kg")
    return out


def reading_block(record: Dict[str, Any], plan: Optional[Dict[str, Any]], lang: str) -> Dict[str, Any]:
    from packing_assistant.tender_packing_link import missing_rows

    en = lang == "en"
    r = _reading(record, plan)
    facts: List[List[str]] = []

    def fact(label_en: str, label_zh: str, value: Any) -> None:
        if value not in (None, "", []):
            facts.append([label_en if en else label_zh, str(value)])

    fact("Sheet", "工作表", r.get("sheet"))
    other = [f"{_short(s.get('name'), 40)} ({_plural(s.get('rows') or 0, 'row')})" if en else f"{_short(s.get('name'), 40)}（{fmt(s.get('rows') or 0)} 行）"
             for s in _dicts(r.get("sheets_not_read"))]
    fact("Sheets not read", "没有读的工作表", (", " if en else "、").join(other))
    header = r.get("header_rows") or ([r["header_row"]] if r.get("header_row") else [])
    fact("Header found in row", "表头在第几行", (" and " if en else "、").join(str(x) for x in header))
    fact("Rows used", "用到的行", fmt(r["rows_used"]) if _num(r.get("rows_used")) is not None else None)
    fact("Pieces", "件数", fmt(r["pieces"]) if _num(r.get("pieces")) is not None else None)
    fact("Mass", "总重", fmt(r["total_kg"]) + " kg" if _num(r.get("total_kg")) is not None else None)
    left = _dicts(r.get("skipped_summary_rows"))
    fact("Total rows left out", "没有计入的合计行", (", " if en else "、").join(_where(s.get("row"), s.get("text"), lang) for s in left[:8])
         + ("" if len(left) <= 8 else " ..."))
    unread = [_short(c, 40) for c in r.get("unmapped_columns") or []]
    fact("Columns not read", "没有读的列", (", " if en else "、").join(unread) or ("none" if en and facts else "无" if facts else None))

    not_used = []
    for row in _dicts(r.get("rows_not_used")):
        where, why = _where(row.get("row"), row.get("mark"), lang), _short((not en and row.get("why_zh")) or row.get("why"), 300)
        not_used.append(f"{where}: {why}" if en else f"{where}：{why}")
    assumed = []
    for a in _dicts(r.get("assumptions")):
        text = _short(a.get("text"), 300)
        rows = [str(x) for x in (a.get("rows") if isinstance(a.get("rows"), list) else [])]
        if not en and a.get("text_zh"):
            text, rows = _short(a["text_zh"], 300), []
        elif not en and str(a.get("code")) in _ASSUME_ZH:
            text = _ASSUME_ZH[str(a.get("code"))]
        if rows and not en:
            text += f"（第 {'、'.join(rows[:12])}{' ……' if len(rows) > 12 else ''} 行）"
        elif rows and not re.search(r"(?i)\brows?\b\s*\d", text):
            text += f" (row{'s' if len(rows) > 1 else ''} {', '.join(rows[:12])}{' ...' if len(rows) > 12 else ''})"
        assumed.append(text)
    if r.get("name_from"):
        col = _short(r["name_from"], 40)
        assumed.append(f"There is no name column, so the column {col} is used as the name" if en else f"没有名称列，用“{col}”列当名称")
    # a cell-unit assumption already tells the conversion
    assumed += _units(r, lang)
    problems = _grouped(_problem_rows(record, r), lang)
    refusal = record.get("plan_refusal") or {}
    if refusal.get("error") == "no_materials" and not problems:
        if unread or not (plan or {}).get("parse", {}).get("column_map"):
            problems = [COLUMNS_NEEDED[0 if en else 1]]
        else:
            problems = ["The list has a header but no panel rows." if en else "清单只有表头，没有板块行。"]
    return {"facts": facts, "rows_not_used": _capped(not_used, lang), "assumptions": _capped(assumed, lang),
            "problems": _capped(problems, lang),
            "sample": sample_lines(record, lang), "rows_missing": len(missing_rows(r)),
            "to_check": sum(1 for a in _dicts(r.get("assumptions")) if a.get("check")),
            "sheets_like_list": [_short(s.get("name"), 40) for s in _dicts(r.get("sheets_not_read")) if s.get("looks_like_list")],
            "columns_not_read": unread, "pieces": _num(r.get("pieces")), "total_kg": _num(r.get("total_kg"))}


# ---------------------------------------------------------------------------------------------------------
# the first line

def _mass_line(record: Dict[str, Any], lang: str) -> Tuple[str, bool]:
    """", heaviest container 12,210 kg of 24,000 kg allowed" and whether a limit is broken. The strictest limit counts."""
    en = lang == "en"
    best: Optional[Tuple[float, float, float, bool]] = None
    seen, unsure, over = None, [], False
    for s in record.get("statements") or []:
        f = s.get("figures") or {}
        if s.get("kind") != "gross_mass" or f.get("reason") == "other_type":
            continue
        gross, cargo, limit = _num(f.get("max_gross_kg")), _num(f.get("max_cargo_kg")), _num(f.get("limit_kg"))
        seen = gross if gross is not None else seen
        over = over or s.get("status") == "gap"
        is_cargo = f.get("limit_basis") == "cargo"
        mass = cargo if is_cargo else gross
        if mass is None or limit is None or s.get("status") == "human_required":
            if s.get("clause"):
                unsure.append(clause_name(s, lang))
            continue
        if best is None or limit - mass < best[0]:
            best = (limit - mass, mass, limit, is_cargo)
    ask = ""
    if unsure:
        ask = f"; a person reads the limit in {', '.join(unsure)}" if en else f"；{'、'.join(unsure)}的限重要由人来看"
    if best is not None:
        _margin, mass, limit, is_cargo = best
        if en:
            return f", heaviest container {fmt(mass)} kg{' of cargo' if is_cargo else ''} of {fmt(limit)} kg allowed{ask}", over
        return f"，最重的一柜{'装货' if is_cargo else '总重'} {fmt(mass)} kg，上限 {fmt(limit)} kg{ask}", over
    if seen is not None and unsure:
        return (f", heaviest container {fmt(seen)} kg{ask}" if en else f"，最重的一柜总重 {fmt(seen)} kg{ask}"), over
    if seen is not None:
        return (f", heaviest container {fmt(seen)} kg (no limit per container was found in the tender)" if en else
                f"，最重的一柜总重 {fmt(seen)} kg（招标文件里没有认出每柜限重）"), False
    return "", False


def headline(record: Dict[str, Any], plan: Optional[Dict[str, Any]], reading: Dict[str, Any], lang: str) -> Dict[str, str]:
    """{"text", "tone": ok | warn | stop, "next"}: the result, and what to do now."""
    en = lang == "en"
    made = record.get("plan")
    pieces, kg = reading["pieces"], reading["total_kg"]
    if pieces is not None and kg is not None:
        listed = f"{_plural(pieces, 'piece')}, {fmt(kg)} kg" if en else f"{fmt(pieces)} 件，{fmt(kg)} kg"
    elif pieces is not None:
        listed = _plural(pieces, "piece") if en else f"{fmt(pieces)} 件"
    else:
        listed = ""
    if made and made.get("can_fit") is True:
        count, ctype = made.get("containers_used"), made.get("container_type")
        mass, over = _mass_line(record, lang)
        text = f"{listed}{', ' if en and listed else '，' if listed else ''}{fmt(count)} x {ctype}{mass}"
        packed = _num((made.get("conservation") or {}).get("pieces_in"))
        n = sum(1 for s in record.get("statements") or [] if s.get("status") == "human_required")
        unmet = [s for s in record.get("statements") or [] if s.get("status") == "gap" and s.get("kind") != "gross_mass"]
        about = {s.get("kind") for s in record.get("statements") or [] if s.get("clause")} - {"site_access", "storage", "unplaced"}
        if over and made.get("limit_not_kept") == "search":
            return {"text": text, "tone": "stop",
                    "next": "Too heavy: to keep the tender's limit the goods would take more containers than the program plans at a time. Upload one floor "
                            "or one zone at a time." if en else "超重：要守住招标文件的上限，需要的柜数超过了程序一次能排的数量。请按楼层或区域分开上传。"}
        model = (plan or {}).get("packaging_model") or made.get("packaging_model") or {}
        if over and _num(model.get("panels_per_unit")) == 1:
            return {"text": text, "tone": "stop",
                    "next": "Too heavy: one single panel with its packing, in an empty container, is already over the tender's limit. Ask what the limit "
                            "means, or change the packing or the container type." if en else
                            "超重：一个柜只装一块板连同包装，就已经超过招标文件的上限。请先问清楚这个上限是怎么算的，或者改包装、换柜型。"}
        if over:
            return {"text": text, "tone": "stop",
                    # the plan keeps the limit wherever more containers help: what is left is one unit that breaks it alone
                    "next": "Too heavy: one crate or stillage in a container is already over the tender's limit. Put fewer panels in each "
                            "(box “Panels per stillage”) or choose another container type, and run it again."
                    if en else "超重：一个柜只放一个箱或架，就已经超过招标文件的上限。请把“每个架放几块板”填小一点，或者换柜型，再排一次。"}
        if packed is not None and pieces is not None and packed != pieces:
            return {"text": text, "tone": "stop",
                    "next": f"Do not use this count: {fmt(packed)} pieces are in the plan, {fmt(pieces)} are on the list." if en else
                            f"这个柜数不能用：清单有 {fmt(pieces)} 件，排进去的只有 {fmt(packed)} 件。"}
        count_row = next((s for s in record.get("statements") or [] if s.get("kind") == "containers_used"), {})
        if (count_row.get("figures") or {}).get("reason") == "laid_flat":
            return {"text": f"{listed}{'. ' if en and listed else '。' if listed else ''}{'No container count' if en else '没有柜数'}", "tone": "stop",
                    "next": "The tender wants the panels lying flat, and the program only plans them standing upright. A person plans this one."
                    if en else "招标文件要求板块平放，程序只会按竖放来排。这一单要由人来排。"}
        ruled_out = next((s for s in record.get("statements") or [] if (s.get("figures") or {}).get("refuses")), None)
        if ruled_out:
            return {"text": text, "tone": "stop",
                    "next": f"{_cap(clause_name(ruled_out, 'en'))} does not accept {ctype} containers. Choose another container type and run it again." if en else
                            f"{clause_name(ruled_out, 'zh')}不接受 {ctype}。请换一种柜型再排。"}
        if unmet:
            rows = [f"{s.get('id')} ({clause_name(s, 'en')})" if en else f"{s.get('id')}（{clause_name(s, 'zh')}）" for s in unmet]
            return {"text": text, "tone": "stop",
                    "next": f"Not met: {', '.join(rows)}. See the table before you use this result." if en else f"不满足：{'、'.join(rows)}。先看下表，再用这个结果。"}
        if not about:
            return {"text": text, "tone": "warn",
                    "next": "No packing or transport clause was found in this tender. Is it the right file, or the right chapter? The count rests on "
                            "the program's own packing alone." if en else "这份招标文件里没有找到包装或运输条款。是不是传错了文件，或者缺了那一章？下面的柜数只按程序自己的包装方式算。"}
        if reading["problems"] or reading["rows_missing"] or reading["sheets_like_list"]:
            return {"text": text, "tone": "warn",
                    "next": "Part of your file is not in this result. See “Read from the list” below before you use the count." if en else
                            "你的文件有一部分没有算进去。用这个柜数之前，先看下面“从清单读到的内容”。"}
        if reading["to_check"]:
            return {"text": text, "tone": "warn",
                    "next": "Check the list first: the program had to assume something that can change the count, see “What the program assumed” below." if en else
                            "先核对清单：有的地方程序是假设的，会影响柜数，见下面“程序的假设”。"}
        types = [s for s in _dicts(record.get("statements")) if s.get("kind") == "container_type" and s.get("clause")]
        # ("20GP containers with accessories shall not exceed 12 t" beside a clause that names the chosen 40HQ is no other choice)
        wanted = None if any(s.get("status") == "covered" for s in types) else next((s for s in types if _other_type_named(s)), None)
        if wanted and (record.get("container") or {}).get("source") == "request":
            named = (wanted.get("figures") or {}).get("clause_names")
            return {"text": text, "tone": "warn",
                    "next": f"You chose {ctype}, and {clause_name(wanted, 'en')} names {named}. Ask whether {ctype} is accepted before you use the count." if en else
                            f"你选的是 {ctype}，{clause_name(wanted, 'zh')}写的是 {named}。先问清楚能不能用 {ctype}，再用这个柜数。"}
        above = [s for s in _dicts(record.get("statements")) if _above_a_limit(s)]
        if above:
            named, mass = above[0], (above[0].get("figures") or {}).get("max_gross_kg")
            return {"text": text, "tone": "warn",
                    "next": f"The heaviest container ({_exact(mass)} kg) is above a limit in {clause_name(named, 'en')}, and the program could not tell whether that limit "
                            "is meant for it. Read the clause before you use the count." if en else
                            f"最重的一柜（{_exact(mass)} kg）超过了{clause_name(named, 'zh')}里的一个上限，程序判断不了这个上限是不是对它说的。先读这一条，再用这个柜数。"}
        if (record.get("container") or {}).get("source") == "default":
            return {"text": text, "tone": "warn",
                    "next": f"The program found no container type in the tender and used {ctype}. If the tender names one, or only accepts another, choose it in the box "
                            "“Container type” and run it again." if en else
                            f"程序没有在招标文件里找到柜型，先按 {ctype} 排的。如果招标写了柜型，或者只接受别的柜型，请在“柜型”里选好再排一次。"}
        bound = next(iter(_dicts(made.get("unit_limits"))), {})
        if _num(bound.get("containers_without")) and _num(count) and 2 * _num(bound["containers_without"]) <= _num(count):
            return {"text": text, "tone": "warn",
                    "next": f"{'These clauses decide' if bound.get('together') else 'One clause decides'} this count: without {_bound_names(bound, 'en')}, "
                            f"{_plural(bound['containers_without'], 'container')} would be enough. Read {'them' if bound.get('together') else 'that clause'} first, see "
                            "“What the count rests on”." if en else
                            f"这个柜数是{'这几条条款' if bound.get('together') else '一条条款'}决定的：没有{_bound_names(bound, 'zh')}的话，"
                            f"{fmt(bound['containers_without'])} 个柜就够。先看一遍原文，见“柜数的依据”。"}
        rules = _dicts((count_row.get("figures") or {}).get("load_rules"))
        if rules:
            return {"text": text, "tone": "warn",
                    "next": f"{', '.join(clause_name(c, 'en') for c in rules[:4])} {'set' if len(rules) > 1 else 'sets'} a number the program did not use. Check the "
                            "count against it, see “What the count rests on”." if en else
                            f"{'、'.join(clause_name(c, 'zh') for c in rules[:4])}里有程序没有用到的数字。请对照它核对柜数，见“柜数的依据”。"}
        return {"text": text, "tone": "ok",
                "next": (f"This is a draft. {_plural(n, 'point needs', 'points need')} a person, see the table." if en else
                         f"这是草稿。有 {n} 条要由人来定，见下表。") if n else ("This is a draft." if en else "这是草稿。")}
    # with rows still to fix, the sum of the readable ones is no result: it stays below, among what was read
    lead = (listed + ". " if en else listed + "。") if listed and not reading["problems"] else ""
    if made:
        search = (plan or {}).get("search") or made.get("search") or {}
        per = _dicts(made.get("per_container"))
        placed, boxes = sum(int(_num(c.get("boxes")) or 0) for c in per), _num(made.get("n_boxes"))
        left = _num(search.get("units_left"))
        left = left if left is not None else (boxes - placed if boxes is not None else None)
        stopped = _num(search.get("stopped_at"))
        stopped = stopped if stopped is not None else _num(made.get("containers_used"))
        need = _num(search.get("needed_at_least"))
        need = need if need is not None and (stopped is None or need > stopped) else None
        if search.get("reason") == "fits":
            stopped = None
        if search.get("limited_by") == "unit":
            return {"text": f"{lead}No container count: some crates or stillages do not go into a {made.get('container_type')}" if en else
                            f"{lead}没有柜数：有的箱或架放不进 {made.get('container_type')}", "tone": "stop",
                    "next": "More containers do not help. Choose a larger container type." if en else "多加几个柜也没有用。请选大一点的柜型。"}
        if en:
            text = f"{lead}No container count: not everything is packed"
            text += f", {_plural(left, 'crate or stillage is', 'crates or stillages are')} left over" if left else ""
            nxt = (f"The program stopped at {_plural(stopped, 'container')}. That is a limit of the program" if stopped is not None else "The search stopped")
            nxt += f"; at least {fmt(need)} are needed" if need is not None else ""
            nxt += ". Upload one floor or one zone at a time, or choose a larger container type."
        else:
            text = f"{lead}没有柜数：货没有全部排进去" + (f"，还剩 {fmt(left)} 个箱或架" if left else "")
            nxt = (f"程序排到第 {fmt(stopped)} 个柜就停了，这是程序的上限" if stopped is not None else "程序停下来了")
            nxt += f"；至少要 {fmt(need)} 个柜" if need is not None else ""
            nxt += "。请按楼层或区域分开上传，或者选大一点的柜型。"
        return {"text": text, "tone": "stop", "next": nxt}
    refusal = record.get("plan_refusal") or {}
    error = str(refusal.get("error") or "")
    why = no_plan_reason(error, lang)
    if len(reading["problems"]) > 1 and error != "container_type_undecided" or (reading["problems"] and error not in _NO_PLAN):
        n = len(reading["problems"])
        why = f"{_plural(n, 'point')} in the list must be corrected first." if en else f"清单里有 {n} 处要先改。"
    text = f"{lead}No plan yet. {why}" if en else f"{lead}还没有排柜。{why}"
    if error == "container_type_undecided":
        nxt = _type_question(record, lang)
    elif error == "unknown_container_type":
        nxt = "Choose 20GP, 40GP, 40HQ or 45HQ." if en else "请选 20GP、40GP、40HQ 或 45HQ。"
    elif error in ("cargo_not_conserved", "no_boxes") or (error not in _NO_PLAN and not reading["problems"]):
        nxt = ("Upload one floor or one zone at a time to find the rows that cause it." if en else "请按楼层或区域分开上传，找出是哪几行的问题。")
    elif error == "physical_split_not_authorized":
        nxt = ("A person has to design the packing for the panels named below. To plan the rest, take these rows out of the list." if en else
               "下面这些板块要由人设计包装。想先排其余的，把这几行从清单里拿掉。")
    else:
        nxt = "Correct the points below in your list, save it and upload it again." if en else "按下面的提示改清单，保存后再传一次。"
    return {"text": text, "tone": "stop", "next": nxt}


def _type_question(record: Dict[str, Any], lang: str) -> str:
    """What the tender says about the container type, and what the person does now."""
    en, named, against = lang == "en", [], []
    for s in _dicts(record.get("statements")):
        f = s.get("figures") or {}
        if s.get("kind") == "container_type" and s.get("clause"):
            refused = [x for x in str(f.get("not_accepted") or "").split(", ") if x]
            against += refused
            named += [x for x in str(f.get("clause_names") or "").split(", ") if x and x not in refused]
    named, against = list(dict.fromkeys(named)), list(dict.fromkeys(against))
    said = ""
    if named:
        said += f"Found in the tender: {', '.join(named)}. " if en else f"招标文件里写的是：{'、'.join(named)}。"
    if against:
        said += f"Not accepted: {', '.join(against)}. " if en else f"不接受：{'、'.join(against)}。"
    if named and all(re.search(r"OT|FR", x) for x in named):
        return said + ("The program cannot plan open-top or flat-rack containers, so a person plans this one." if en else "程序不会排开顶柜和框架柜，这一单要由人来排。")
    if len(named) == 1 and named[0].endswith("ft"):
        why = "The tender gives only the size. " if en else "招标文件只写了尺寸。"
    elif len(named) > 1:
        why = "The tender allows more than one type, or gives only a size. " if en else "招标文件允许几种柜型，或者只写了尺寸。"
    else:
        why = ""
    return said + why + ("Choose one in the box “Container type” and press the button again." if en else "请在“柜型”里选一种，再点一次按钮。")


def _tare(model: Dict[str, Any], lang: str) -> str:
    """"430 kg", or "340 to 390 kg (2,530 kg in all)" when the frames differ."""
    most, least, total = (_num(model.get(k)) for k in ("tare_kg_each", "tare_kg_each_min", "tare_kg_total"))
    if least is None or least == most:
        return f"{_exact(most)} kg"
    if lang == "en":
        return f"{_exact(least)} to {_exact(most)} kg" + (f" ({_exact(total)} kg in all)" if total else "")
    return f"{_exact(least)} 到 {_exact(most)} kg"


def _limit_line(made: Dict[str, Any], lang: str) -> str:
    """The tender's limit per container, where it decides the count: it is money."""
    held = made.get("load_limit") or {}
    if not held.get("limit_kg"):
        return ""
    fewer, used = _num(held.get("containers_without")), _num(made.get("containers_used"))
    more = fewer is not None and used is not None and fewer < used
    return (f"Every container is kept within the {_exact(held['limit_kg'])} kg of {clause_name(held, 'en')}"
            + (f"; without that limit {_plural(fewer, 'container')} would be enough." if more else ".") if lang == "en" else
            f"每柜都按{clause_name(held, 'zh')}的上限 {_exact(held['limit_kg'])} kg 来装" + (f"；不守这个上限的话 {fmt(fewer)} 个柜就够。" if more else "。"))


def _bound_names(bound: Dict[str, Any], lang: str) -> str:
    """"Clause 5.2", "Clause 5.2 and Clause 7.3"."""
    names = [clause_name(p, lang) for p in _dicts(bound.get("together")) or [bound]]
    return (" and " if lang == "en" else "和").join([(", " if lang == "en" else "、").join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _unit_limit_lines(record: Dict[str, Any], lang: str, quote: Any = None) -> List[str]:
    """Each limit per stillage, crate or lift that changes the count, with its clause: it may have been meant for something else."""
    made, en, out = record.get("plan") or {}, lang == "en", []
    unit, used = _holder(made.get("packaging_model") or {}), _num(made.get("containers_used")) or 0
    quote = quote or (lambda place: "")

    def words(p: Dict[str, Any]) -> str:
        most, limit = _num(p.get("max_panels")), p.get("limit_kg")
        if en:
            return ", ".join(x for x in (f"no {unit[0]} above {_exact(limit)} kg" if limit else "", f"at most {_plural(most, 'panel')} in each {unit[0]}" if most else "") if x)
        return "，".join(x for x in (f"每{unit[1]}不超过 {_exact(limit)} kg" if limit else "", f"每{unit[1]}最多 {fmt(most)} 块" if most else "") if x)

    for bound in _dicts(made.get("unit_limits")):
        places = _dicts(bound.get("together")) or [bound]
        fewer = _num(bound.get("containers_without")) or 0
        if en:
            said = " ".join(f"{_cap(clause_name(p, 'en'))}: {words(p)}.{quote(p)}" for p in places)
            it = "them" if len(places) > 1 else "it"
            out.append(f"{said} Without {it}, {_plural(fewer, 'container')} would be {'enough' if fewer < used else 'needed'}. "
                       f"Check that {'they mean' if len(places) > 1 else 'the clause means'} the loaded {unit[0]}s.")
        else:
            said = "".join(f"{clause_name(p, 'zh')}：{words(p)}。{quote(p)}" for p in places)
            out.append(f"{said}没有{'这几条' if len(places) > 1 else '这一条'}的话，{'' if fewer < used else '要 '}{fmt(fewer)} 个柜{'就够' if fewer < used else ''}。"
                       f"请核对说的是不是装好板块的{unit[1]}。")
    return out


def _other_type_named(s: Dict[str, Any]) -> bool:
    """A row about the container type whose clause names another one than the plan uses ("40HQ" for a plan in 20GP; "40 ft" is no other
    type than 40HQ, only less exact)."""
    f = s.get("figures") or {}
    ctype, named = str(f.get("plan_container_type") or ""), str(f.get("clause_names") or "")
    return bool(s.get("kind") == "container_type" and s.get("clause") and s.get("status") != "covered" and ctype and named
                and ctype not in named and f"{ctype[:2]} ft" not in named)


def _above_a_limit(s: Dict[str, Any]) -> bool:
    """A clause with several limits, or one that does not say what it counts, and a container of the plan that is above the lowest."""
    f = s.get("figures") or {}
    if s.get("kind") != "gross_mass" or s.get("status") != "human_required" or not s.get("clause"):
        return False
    limits = [x for x in (_num(v) for v in (f.get("limit_kg") if isinstance(f.get("limit_kg"), list) else [f.get("limit_kg")])) if x]
    mass = _num(f.get("max_cargo_kg" if f.get("limit_basis") == "cargo" else "max_gross_kg"))
    return bool(limits and mass and mass > min(limits))


def _holder(model: Dict[str, Any]) -> Tuple[str, str]:
    """What the panels stand in: ("stillage", "架") or ("crate", "箱")."""
    return ("crate", "箱") if model.get("kind") != "stillage" or model.get("holder") == "crate" else ("stillage", "架")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def basis_lines(record: Dict[str, Any], plan: Optional[Dict[str, Any]], lang: str) -> List[str]:
    """What the count rests on, one line for each reading of the tender that steers it, with the clause's own words: a person sees
    in ten seconds whether the program understood the few sentences that matter."""
    en, made = lang == "en", record.get("plan") or {}
    if made.get("can_fit") is not True:
        return [x for x in (packaging_line(record, plan, lang),) if x]
    decision = record.get("container") or {}
    count = next((s for s in _dicts(record.get("statements")) if s.get("kind") == "containers_used"), {})

    def said(place: Dict[str, Any], figures: Optional[Dict[str, Any]] = None) -> str:
        words = place.get("text") if figures is None and "id" not in place and place.get("text") else _excerpt(
            _own_words(clause_text(place, record), place.get("clause")), 220, [figures or place])
        return (f" “{words}”" if en else f"“{words}”") if words else ""

    ctype = made.get("container_type")
    if decision.get("source") == "tender_clause" and count.get("clause"):
        words = said(count, {"container_type": ctype})
        lines = [f"{ctype} comes from {clause_name(count, 'en')}:{words}" if en else f"柜型 {ctype} 来自{clause_name(count, 'zh')}：{words}"]
    elif decision.get("source") == "request":
        lines = [f"{ctype} is the type you chose." if en else f"柜型 {ctype} 是你选的。"]
        types = [s for s in _dicts(record.get("statements")) if s.get("kind") == "container_type" and s.get("clause")]
        ruling = [s for s in types if (s.get("figures") or {}).get("refuses")]
        for s in ruling or ([] if any(s.get("status") == "covered" for s in types) else types):
            f = s.get("figures") or {}
            if f.get("refuses") or f.get("clause_names"):
                lines[0] += ((f" {_cap(clause_name(s, 'en'))} {'does not accept it' if f.get('refuses') else 'names ' + str(f['clause_names'])}:" if en else
                              f"{clause_name(s, 'zh')}{'不接受它' if f.get('refuses') else '写的是 ' + str(f['clause_names'])}：") + said(s, {"container_type": ctype}))
                break
    else:
        lines = [f"No container type was recognised in the tender, so {ctype} is assumed." if en else f"没有在招标文件里认出柜型，先按 {ctype} 算。"]
    if (count.get("figures") or {}).get("reason") == "laid_flat":
        flat = next((s for s in _dicts(record.get("statements")) if s.get("kind") == "handling" and s.get("status") == "gap"), {})
        return [*lines, f"{_cap(clause_name(flat, 'en'))} wants the panels lying flat:{said(flat)}" if en else f"{clause_name(flat, 'zh')}要求板块平放：{said(flat)}"]
    lines.append(packaging_line(record, plan, lang))
    lines += _unit_limit_lines(record, lang, said)
    for s in _dicts(record.get("statements")):
        f = s.get("figures") or {}
        if s.get("kind") == "per_package_limit" and s.get("status") == "gap" and _num(f.get("heaviest_unit_kg")):
            limit = _exact(f.get("limit_kg")) if not isinstance(f.get("limit_kg"), list) else " / ".join(_exact(x) for x in f["limit_kg"])
            alone = _per_panel(f) and _num(f.get("heaviest_panel_kg"))
            mass = _exact(alone or f["heaviest_unit_kg"])
            lines.append((f"{_cap(clause_name(s, 'en'))} is not kept: the limit is {limit} kg, and the heaviest {'panel on the list' if alone else str(f.get('heaviest_unit') or 'stillage') + ' of the plan'} "
                          f"is {mass} kg." if en else
                          f"{clause_name(s, 'zh')}没有守住：上限是 {limit} kg，" + ("清单上最重的一块板" if alone else f"计划中最重的一个{_NOUN_ZH.get(str(f.get('heaviest_unit')), '架')}")
                          + f"有 {mass} kg。") + said(s, f))
    line = _limit_line(made, lang)
    lines.append(line + said(made["load_limit"]) if line else "")
    for place in _dicts((count.get("figures") or {}).get("load_rules"))[:4]:
        lines.append(f"Not used in the count, check it yourself: {clause_name(place, 'en')}.{said(place)}" if en else
                     f"柜数没有用到这一条，请自己核对：{clause_name(place, 'zh')}。{said(place)}")
    return [x for x in lines if x]


def packaging_line(record: Dict[str, Any], plan: Optional[Dict[str, Any]], lang: str) -> str:
    """The packing model the planner used, in one or two sentences."""
    en = lang == "en"
    made = record.get("plan") or {}
    model = (plan or {}).get("packaging_model") or made.get("packaging_model") or {}
    if model:
        # one or two sentences; the row about the number of containers has the planner's own text with every assumption
        asked, hit = _num(model.get("panels_per_stillage_asked")), [str(x) for x in model.get("limits_hit") or []]
        unit, unit_zh = _holder(model)
        per, units, crates, tare = _num(model.get("panels_per_unit")), _num(model.get("units")), _num(model.get("crates")), _num(model.get("tare_kg_each"))
        if model.get("kind") not in ("stillage", "crate") or not per or not units:
            return _short(model.get("text"), 400)
        if model["kind"] == "stillage":
            why = {"mass": (f"the mass limit of a {unit}", f"每个{unit_zh}的限重"), "width": ("the width of the container door", "柜门的宽度"),
                   "count": ("what the tender allows", "招标文件允许的块数")}
            typed = ""
            if asked and hit:
                over_en, over_zh = " and ".join(why.get(h, (h, h))[0] for h in hit), "和".join(why.get(h, (h, h))[1] for h in hit)
                # "over the limit, so at most 8" makes no sense for a wish of 8: the lighter panels keep it, the heavier ones do not
                typed = ((f"You asked for {_plural(asked, 'panel')} in each {unit}. For some of the panels that is over {over_en}, so those {unit}s hold fewer. " if en else
                          f"你填了每{unit_zh} {fmt(asked)} 块。有的板块这样放会超过{over_zh}，那几{unit_zh}放得少一些。") if per == asked else
                         f"You asked for {_plural(asked, 'panel')} in each {unit}. That is over {over_en}, so the plan uses at most {fmt(per)}. " if en else
                         f"你填了每{unit_zh} {fmt(asked)} 块，超过了{over_zh}，所以按每{unit_zh}最多 {fmt(per)} 块算。")
            size = [_num(x) for x in model.get("largest_unit_mm") or []]
            size_en = f"up to {size[0] / 1000:.2f} m long, {size[1] / 1000:.2f} m wide and {size[2] / 1000:.2f} m high" if len(size) == 3 and all(size) else ""
            size_zh = f"最大 {size[0] / 1000:.2f} × {size[1] / 1000:.2f} × {size[2] / 1000:.2f} 米（长 × 宽 × 高）" if size_en else ""
            if en:
                return (typed + f"The panels stand upright in {_plural(units, unit)} with up to {_plural(per, 'panel')} in each"
                        + (f", {size_en}" if size_en else "") + (f"; {_plural(crates, 'other crate' if unit == 'crate' else 'crate')} for the other pieces" if crates else "")
                        + (f"; an empty {unit} is taken as {_tare(model, 'en')}" if tare else "") + ". These are assumptions: check them with your packer.")
            return (typed + f"板块竖着放在{'木箱' if unit == 'crate' else '架子'}里算：共 {fmt(units)} 个{unit_zh}，每{unit_zh}最多 {fmt(per)} 块" + (f"，{size_zh}" if size_zh else "")
                    + (f"，每个空{unit_zh}按 {_tare(model, 'zh')} 算" if tare else "")
                    + (f"；不是平板的货另装 {fmt(crates)} 个箱" if crates else "") + "。这些是程序的假设，请和包装方核对。")
        enough = _num(model.get("enough_by_volume"))
        if en:
            return (f"The count rests on {_plural(units, 'crate')} with up to {_plural(per, 'piece')} in each."
                    + (" Upright stillages usually take more panels, so the real count can be lower." if model.get("flat_panels", True) else
                       f" By mass and volume {_plural(enough, 'container')} may be enough: these crates are simple, so ask your packer." if enough else ""))
        return (f"柜数是按 {fmt(units)} 个箱、每箱最多 {fmt(per)} 件算的。"
                + ("用竖放的架子运，通常能装得更多，实际柜数可能更少。" if model.get("flat_panels", True) else
                   f"按重量和体积看，{fmt(enough)} 个柜可能就够：程序的装箱方式比较简单，请问一下包装方。" if enough else ""))
    boxes, pieces = _num(made.get("n_boxes")), _num((made.get("conservation") or {}).get("pieces_in"))
    if made.get("can_fit") is not True or not boxes or not pieces or boxes < pieces:
        return ""
    return ("The count assumes one panel per crate. Upright stillages usually take more, so the real count can be lower." if en else
            "柜数是按一块板一个箱算的。用竖放的架子运，通常能装得更多，实际柜数可能更少。")


# ---------------------------------------------------------------------------------------------------------
# one row per clause

def _ask_zh(words: str) -> str:
    """The clause's own words ("purpose-made steel stillages") by the thing they name; others stay as written."""
    count = re.fullmatch(r"no more than (\d+) panels? in each", words)
    if count:
        return f"每架不超过 {count.group(1)} 块"
    if words in _ASKS_ZH or re.match(r"no[tn]?\b", words):
        return _ASKS_ZH.get(words, words)
    advance = re.search(r"(\d+)[ -]*(?:hours?|hrs?).{0,12}(?:advance|notice)", words)
    return (f"提前 {advance.group(1)} 小时通知" if advance else "A 字架" if re.search(r"(?i)a[\s-]?frame", words) else
            "钢架" if re.search(r"(?i)stillage|steel (?:rack|frame)", words) else words)


def _asks_zh(words: Any) -> str:
    # a term in double quotes is the clause's own sentence ("Stillages shall not be stacked more than two high."): kept whole
    terms = [w.strip() for w in re.findall(r'\s*"[^"]*"|[^,]+', str(words or "")) if w.strip()]
    return "、".join(dict.fromkeys(f"“{w[1:-1]}”" if w.startswith('"') and w.endswith('"') and len(w) > 1 else _ask_zh(w) for w in terms))


_ACCESS_ZH = (("no deliveries", "不得送货"), ("delivery hours", "送货时间"), ("working hours", "工作时间"), ("site hours", "工地时间"))


def _access_zh(terms: Any) -> str:
    """The site access terms with their first words in Chinese; what stands in quotes stays as the tender wrote it."""
    out = []
    for part in re.split(r'("[^"]*")', str(terms or "")):
        if len(part) > 1 and part.startswith('"'):
            out.append(f"“{part[1:-1]}”")
            continue
        for en, zh in _ACCESS_ZH:
            part = re.sub(rf"\b{en}\b", zh, part)
        out.append(part)
    return "".join(out)


def _quoted(s: Dict[str, Any], record: Dict[str, Any], limit: int = 90) -> str:
    """The clause's own words, for a sentence that would otherwise only say that there is a requirement."""
    text = _own_words(clause_text(s, record), s.get("clause"))
    return f"原文：“{_short(text, limit)}”。" if text else ""


def statement_zh(s: Dict[str, Any], record: Dict[str, Any]) -> str:
    """The Chinese sentence for one statement, from its kind, status and figures. "" for a kind not known here."""
    kind, status = s.get("kind"), s.get("status")
    kept = (record.get("plan") or {}).get("conservation") or {}
    # what the statement does not repeat is in the plan it was made from
    f = {**{k: (record.get("plan") or {}).get(k) for k in ("container_type", "containers_used")}, "pieces": kept.get("pieces_in"),
         "cargo_net_kg": kept.get("kg_in"), **{k: v for k, v in (s.get("figures") or {}).items() if v is not None}}
    where = clause_name(s, "zh") if s.get("clause") else ""
    at = f"{where}：" if where else ""
    made = record.get("plan")
    fits = bool(made and made.get("can_fit") is True)
    no_plan = "没有全部排进去，不能报柜数" if made else "还没有排柜结果"
    if kind == "container_type":
        ctype = f.get("plan_container_type") or f.get("container_type")
        if status == "covered" and ctype:
            return f"{at}用 {ctype} 柜运，排柜也是按 {ctype} 算的。"
        if not s.get("clause"):
            return (f"程序没有在招标文件里认出柜型，先按 {ctype} 排。" if fits else f"程序没有在招标文件里认出柜型；{no_plan}。") + "请物流确认用哪种柜。"
        if f.get("with_approval_only") and not f.get("clause_names"):
            return f"{at}{f['with_approval_only']} 柜要先得到批准才能用" + (f"，这次排柜用的是 {ctype}" if fits else "") + "。要用的话，请先申请批准。"
        if f.get("refuses"):
            return f"{at}不接受 {f['refuses']}，排柜用的却是 {ctype}。请换一种柜型再排。"
        return f"{at}写的是 {f.get('clause_names') or '（见原文）'}，" + (f"排柜用的是 {ctype}" if fits else no_plan) + "。请物流确认柜型。"
    if kind == "containers_used":
        if not fits:
            return f"{at}{no_plan}。"
        weighed = "毛重" if f.get("weight_basis") == "gross" else "净重"
        text = (f"{at}清单上的 {_exact(f.get('pieces'))} 件（{weighed} {_exact(f.get('cargo_net_kg'))} kg）全部装进 "
                f"{f.get('containers_used')} 个 {f.get('container_type')} 柜。")
        held = (made or {}).get("load_limit") or {}
        if held.get("limit_kg"):
            fewer = held.get("containers_without")
            text += (f"每柜都没有超过{clause_name(held, 'zh')}的 {_exact(held['limit_kg'])} kg"
                     + (f"；不守这个上限的话 {fewer} 个柜就够。" if fewer and _num(fewer) < (_num(f.get("containers_used")) or 0) else "。"))
        unclear = "条款没有说清楚这个上限含不含柜体自重，程序按“含”来排；如果只算货，柜数可能更少。请物流问清楚。" if held.get("basis") == "unstated" else ""
        # why it is not simply "covered": the same reason as in the English sentence
        text += "".join(_unit_limit_lines(record, "zh"))
        rules = _dicts(f.get("load_rules"))
        text += f"{'、'.join(clause_name(c, 'zh') for c in rules[:4])}里还有程序没有用到的数字，请对照它核对柜数。" if rules else ""
        open_packing = ("" if not f.get("packaging_open") else
                        "招标文件没有写板块怎么包装，程序按大块平板通常的做法，让板块竖着放在架子上来算；架子的大小、自重和每架块数都是假设，请和包装方核对。")
        return text + unclear + open_packing + {"packaging": "柜数按程序假设的箱或架计算，和招标要求的包装不一定相同，请物流和包装方核实。",
                       "assumed": "读清单时用了假设（见“程序的假设”），请先核对。",
                       "laid_flat": "但是招标文件要求板块平放，程序只会按竖放来排，这个柜数不能用，要由人来排。",
                       "over_limit": "但是这样装超过了招标文件的每柜上限，守住上限以后柜数会变，先不要报。",
                       "left_out": "但是清单有一部分没有算进去（见“没有用到的行”），补上以后再报柜数。",
                       "type_changed": "排柜用的柜型和选的不一样，请物流先确认。",
                       "no_clause": "招标文件没有写明这个柜型，先确认柜型，再报柜数。"}.get(
                           str(f.get("reason") or ("packaging" if status == "partial" and not open_packing else "no_clause" if status == "human_required" else "")), "")
    if kind == "gross_mass":
        limit, gross, cargo = _num(f.get("limit_kg")), _num(f.get("max_gross_kg")), _num(f.get("max_cargo_kg"))
        if f.get("reason") == "other_type":
            many = f.get("limit_kg")
            listed = " / ".join(_exact(x) for x in many) if isinstance(many, list) else _exact(many)
            return f"{at}{f.get('limit_for')} 柜每柜不超过 {listed} kg。这次用的是 {f.get('container_type')}，没有用到这种柜，这个上限和这次排柜无关。"
        if not s.get("clause"):
            return ("没有在招标文件里认出每柜限重。报重量之前，请人查一遍招标文件（总重、载重、吊装或道路限制）。"
                    + (f"现在最重的一柜约 {_exact(gross)} kg。" if gross is not None else ""))
        if limit is None:
            many = f.get("limit_kg")
            listed = "、".join(_exact(x) + " kg" for x in many) if isinstance(many, list) else ""
            return at + (f"写了几个重量（{listed}），程序不能判断用哪一个。请物流看原文决定。" if listed else "程序没有读出确定的限重。请物流看原文。")
        basis = "装货重量" if f.get("limit_basis") == "cargo" else "总重"
        if gross is None or not fits:
            return f"{at}每柜{basis}不超过 {_exact(limit)} kg；{no_plan}，还不能对照。"
        stated = "（条款没有说清楚含不含柜体自重，这里按含来算）" if f.get("limit_basis") == "unstated" else ""
        text = (f"{at}每柜{basis}不超过 {_exact(limit)} kg{stated}。最重的一柜{'是第 ' + str(f['heaviest_container_no']) + ' 柜' if f.get('heaviest_container_no') else ''}："
                f"货和箱架 {_exact(cargo or 0)} kg，" + (f"加柜体自重约 {_exact(f['container_tare_kg'])} kg，" if f.get("container_tare_kg") else "")
                + f"总重约 {_exact(gross)} kg")
        margin = _num(f.get("margin_kg"))
        if status == "gap":
            over = (cargo if f.get("limit_basis") == "cargo" else gross) - limit
            return text + f"，超出 {_exact(round(over, 1))} kg，不满足这一条，要重新排。"
        text += f"，离上限还有 {_exact(margin)} kg。" if margin is not None else "。"
        if status == "partial":
            model = (record.get("plan") or {}).get("packaging_model") or {}
            if model.get("kind") == "stillage" and _num(model.get("tare_kg_each")):
                return text + f"每个空{_holder(model)[1]}按 {_tare(model, 'zh')} 算，这是程序的假设，垫料没有算进去，签 VGM 之前请核实。"
            return text + "招标要求的包装和垫料的重量没有全部算进去，签 VGM 之前请核实。"
        if status == "human_required":
            return text + {"dense": "这一条里数字太多，程序没有逐个读，请人读一遍原文。", "no_tare": "程序没有这种柜的自重，请物流核对总重。"}.get(
                str(f.get("reason")), "条款没有说清楚限重含不含柜体自重，请物流确认。")
        return text + "垫料和绑扎材料没有算进去，以签字的 VGM 为准。"
    if kind == "per_package_limit":
        many = f.get("limit_kg")
        listed = " / ".join(_exact(x) for x in many) if isinstance(many, list) else _exact(many)
        noun = " / ".join(_NOUN_ZH.get(w.strip(), w.strip()) for w in str(f.get("limit_per") or "package").split("/"))
        text = f"{at}每个{noun}不超过 {listed} kg。这是单个{noun}的限制，不是整柜的。"
        panel, unit = _num(f.get("heaviest_panel_kg")), _num(f.get("heaviest_unit_kg"))
        text += f"清单上最重的一块板是 {_exact(panel)} kg。" if panel is not None else ""
        text += f"排柜里最重的一个箱或架约 {_exact(unit)} kg。" if unit is not None else ""
        gear = _num(f.get("left_for_gear_kg"))
        text += f"吊索、吊梁和吊钩没有算在里面，留给它们的只有 {_exact(gear)} kg。" if gear is not None and status != "gap" else ""
        return text + ("已经超过限制，要改包装或分开装。" if status == "gap" else "请包装设计逐个核对。")
    if kind == "securing":
        if not s.get("clause"):
            return "没有认出绑扎条款。每个柜仍然要有绑扎方案（CTU 规则），由有资格的人设计并签字。"
        return f"{at}要按这一条做绑扎。程序不算绑扎，由有资格的人设计并签字。"
    if kind == "handling":
        text = f"{at}要求：{_asks_zh(f.get('asks_for')) or '特定的包装和搬运方式'}。"
        if _num(f.get("max_panels")) and _num(f.get("panels_per_unit")):
            text += f"排柜时每{_holder((record.get('plan') or {}).get('packaging_model') or {})[1]}最多放了 {fmt(f['panels_per_unit'])} 块" + ("，超过了要求，要改。" if status == "gap" else "。")
        return text + "其余的程序没有逐项验证，请物流确认能做到。" if "排柜时" in text else text + "程序没有逐项验证，请物流确认能做到。"
    if kind == "crate_structure":
        if not f.get("n_boxes"):
            return f"箱架强度：{no_plan}。"
        parts = [f"{label} {_exact(f.get(key))}" for key, label in (("pass", "通过"), ("needs_reinforcement", "要加强"), ("fail", "不通过"),
                                                                   ("pending_design", "待详细设计")) if _num(f.get(key))]
        return f"一共 {_exact(f['n_boxes'])} 个箱或架。程序自己的结构粗算：{'，'.join(parts) or '没有结论'}。请包装设计确认。"
    if kind == "delivery_sequence":
        asked = f"（招标还要求：{_asks_zh(f['asks_for'])}）" if f.get("asks_for") else ""
        return f"{at}要按顺序到货{asked}。{_quoted(s, record)}程序按装得下来排，没有按楼层或安装顺序分柜，按顺序分柜时柜数可能增加。请项目经理确定到货顺序。"
    if kind == "site_access":
        limit = f.get("vehicle_limit_kg")
        listed = " / ".join(_exact(x) for x in limit) if isinstance(limit, list) else _exact(limit) if limit else ""
        return (f"{at}进场有条件" + (f"（{_access_zh(f['access_terms'])}）" if f.get("access_terms") else "") + (f"，车辆总重不超过 {listed} kg" if listed else "")
                + ("。单是最重的一柜就已经超过车辆限重，要改。" if status == "gap" else "。")
                + _quoted(s, record) + "程序不检查车辆大小、重量和送货时间，请项目经理安排。")
    if kind == "storage":
        return f"{at}对堆放或场外堆场有要求。{_quoted(s, record)}程序不安排堆放，请项目经理确认地点、面积和费用。"
    if kind == "logistics_plan_submission":
        return (f"{at}要求提交物流或包装方案。" + ("附上的是排柜草稿，要由人确认内容、格式和提交日期。" if fits else f"{no_plan}，没有方案可以附。"))
    if kind == "unplaced":
        quoted = f.get("quoted")
        return (f"{at}提到了重量或集装箱，程序没能判断它限制什么" + (f"：“{quoted}”" if quoted else "") + "。请人读一遍，看它是否影响排柜。")
    return ""


_WHO = {"logistics": ("logistics", "物流"), "packing designer": ("the packing designer", "包装设计"), "project manager": ("the project manager", "项目经理"),
        "competent person (lashing)": ("a competent person", "有资格的绑扎人员")}


#: the longest clause a reply sentence repeats in full; of a longer one the sentences with its figures, and dots for the rest
_REPLY_QUOTE = 420
#: refusals of the planner that say: these panels do not travel in this container
_DOES_NOT_GO = ("panel_too_high_to_stand", "panel_too_long_in_frame", "oversize_for_container", "crate_too_large_for_door", "piece_too_heavy_for_container",
                "physical_split_not_authorized")


def _same(s: Dict[str, Any]) -> str:
    """One clause, by its fingerprint: two sections can both have a clause 1.2."""
    return str(s.get("clause_sha256") or s.get("clause"))


def _per_panel(f: Dict[str, Any]) -> bool:
    """Whether the limit is one for a single panel."""
    return {w.strip() for w in str(f.get("limit_per") or "").split("/")} <= {"panel", "piece", "unit", "item"}


def _plan_figure(s: Dict[str, Any], made: Dict[str, Any], lang: str) -> str:
    """What the plan shows beside the clause a statement answers: "The heaviest planned container is 21,400 kg gross."."""
    en, kind, f = lang == "en", s.get("kind"), {k: v for k, v in (s.get("figures") or {}).items() if v is not None}
    unit, unit_zh = _holder(made.get("packaging_model") or {})
    if kind == "gross_mass":
        cargo_only = f.get("limit_basis") == "cargo"
        mass = _num(f.get("max_cargo_kg" if cargo_only else "max_gross_kg"))
        return "" if mass is None or f.get("reason") == "other_type" else (
            f"The heaviest planned container is {_exact(mass)} kg {'of cargo' if cargo_only else 'gross'}." if en else
            f"计划中最重的一柜{'装货' if cargo_only else '总重'} {_exact(mass)} kg。")
    if kind == "per_package_limit":
        if _per_panel(f):
            panel = _num(f.get("heaviest_panel_kg"))
            return "" if panel is None else f"The heaviest panel on the list is {_exact(panel)} kg." if en else f"清单上最重的一块板是 {_exact(panel)} kg。"
        heaviest, word = _num(f.get("heaviest_unit_kg")), str(f.get("heaviest_unit") or unit)
        return "" if heaviest is None else (f"The heaviest planned {word}, with its panels, is {_exact(heaviest)} kg." if en else
                                            f"计划中最重的一个{_NOUN_ZH.get(word, unit_zh)}连板块 {_exact(heaviest)} kg。")
    if kind == "handling" and _num(f.get("max_panels")) and _num(f.get("panels_per_unit")):
        return f"The plan puts at most {fmt(f['panels_per_unit'])} in each {unit}." if en else f"计划中每{unit_zh}最多 {fmt(f['panels_per_unit'])} 块。"
    return ""


def _comply(rows: Sequence[Dict[str, Any]], record: Dict[str, Any], figures: Sequence[str], who: str, lang: str) -> str:
    """The sentence that answers a clause in the clause's own words. The program paraphrased once: "Empty stillages shall be
    collected from Site within 5 days" became "The panels will be packed as required: stillages". It now repeats what is asked, puts
    the plan's figure beside it and names who has to confirm it; what it did not understand stands there for everybody to read. ``rows``: the rows of the table about this clause."""
    s, en = rows[0], lang == "en"
    words = _excerpt(_own_words(clause_text(s, record), s.get("clause")), _REPLY_QUOTE, [x.get("figures") or {} for x in rows])
    if not words:
        return ""
    cite = str(s.get("cite") or "")
    numbered = not re.search(r'["“]', cite)
    shown = " ".join(figures) if en else "".join(figures)
    if en:
        # an English reply to a Chinese tender: the program does not translate, and says so where the words are missing
        quoted = f"[translate: {words}]" if len(_CJK.findall(words)) > 4 else f"“{words}”"
        return f"We will comply with {clause_name(s, 'en') if numbered else 'this requirement'}: {quoted}{' ' + shown if shown else ''}{who}"
    return f"{clause_name(s, 'zh') if numbered else '招标文件'}要求“{words.rstrip('。')}”，我方照此执行。{shown}{who.strip()}"


def reply_sentences(record: Dict[str, Any], lang: str) -> Dict[str, str]:
    """The sentences that can go into the reply, by statement. The program words two of them itself, from the plan: the container
    type and the count. Every other clause is answered in its own words (_comply), once for each clause however many rows of the
    table it has. Nothing for a row without a clause and for a clause the plan does not meet or may not meet: a limit that is broken, a
    container above one of several limits, another container type than the clause names, panels that do not pass the door the way it wants
    them. What the plan does not show carries the name of who confirms it, in brackets; a clause with a part that the program did not
    use says so there."""
    en = lang == "en"
    made = record.get("plan") or {}
    fits = made.get("can_fit") is True
    kept = made.get("conservation") or {}
    out: Dict[str, str] = {}
    by_clause: Dict[str, List[Dict[str, Any]]] = {}
    rows_of: Dict[str, List[Dict[str, Any]]] = {}
    ruled_out = any((s.get("figures") or {}).get("refuses") for s in _dicts(record.get("statements")))
    unused = {_same(c) for s in _dicts(record.get("statements")) for c in _dicts((s.get("figures") or {}).get("load_rules"))}
    # the panels do not go into this container the way the clause wants them
    impossible = str((record.get("plan_refusal") or {}).get("error") or "") in _DOES_NOT_GO

    def confirm(s: Dict[str, Any], more: str = "") -> str:
        who = _WHO.get(str(s.get("owner")), ("a person", "负责人"))
        return "" if s.get("status") == "covered" else f" [confirm: {who[0]}{more}]" if en else f"［请{who[1]}确认{more}］"

    for s in _dicts(record.get("statements")):
        kind, status, ident = s.get("kind"), s.get("status"), str(s.get("id"))
        out[ident] = ""
        if s.get("clause"):
            rows_of.setdefault(_same(s), []).append(s)
        f = {**{k: made.get(k) for k in ("container_type", "containers_used")}, "pieces": kept.get("pieces_in"), "cargo_net_kg": kept.get("kg_in"),
             **{k: v for k, v in (s.get("figures") or {}).items() if v is not None}}
        where = clause_name(s, lang)
        at = (f" ({where})" if en else f"（{where}）") if s.get("clause") else ""
        if kind == "container_type":
            ctype, named = f.get("plan_container_type") or f.get("container_type"), f.get("clause_names")
            if not (fits and ctype and s.get("clause")) or status == "gap":
                continue
            if f.get("refuses"):
                continue                                # nobody proposes what the clause rules out
            if status == "covered":
                out[ident] = f"The panels will be shipped in {ctype} containers{at}." if en else f"我方采用 {ctype} 集装箱运输{at}。"
            elif named:
                # the clause names something else, or a size only: said as a proposal, never as if the clause were met
                out[ident] = (f"We propose {ctype} containers; {where} names {named}.{confirm(s)}" if en else
                              f"我方建议采用 {ctype} 集装箱；{where}写的是 {named}。{confirm(s)}")
        elif kind == "containers_used":
            if not fits or ruled_out or status == "gap" or f.get("reason") in ("left_out", "over_limit", "type_changed", "laid_flat"):
                continue
            rules = [clause_name(c, lang) for c in _dicts(f.get("load_rules"))[:4]]
            also = "" if not rules else f"; check it against {', '.join(rules)}" if en else f"，并对照{'、'.join(rules)}"
            gross = f.get("weight_basis") == "gross"
            out[ident] = (f"We plan {f.get('containers_used')} x {f.get('container_type')} for {_exact(f.get('pieces'))} pieces ({_exact(f.get('cargo_net_kg'))} kg "
                          f"{'gross' if gross else 'net'}){at}.{confirm(s, also)}" if en else
                          f"计划用 {f.get('containers_used')} 个 {f.get('container_type')} 集装箱，运 {_exact(f.get('pieces'))} 件（{'毛重' if gross else '净重'} "
                          f"{_exact(f.get('cargo_net_kg'))} kg）{at}。{confirm(s, also)}")
        elif s.get("clause") and kind != "unplaced":
            by_clause.setdefault(_same(s), []).append(s)
    for clause, rows in by_clause.items():
        about = rows_of[clause]
        if any(s.get("status") == "gap" or _above_a_limit(s) or _other_type_named(s) or (s.get("figures") or {}).get("refuses") for s in about) \
                or all((s.get("figures") or {}).get("reason") == "other_type" for s in rows) \
                or impossible and {s.get("kind") for s in about} & {"container_type", "containers_used", "handling", "gross_mass", "per_package_limit", "crate_structure"}:
            continue
        part = clause in unused or any(s.get("kind") == "unplaced" for s in about)
        # one sentence for the clause; who confirms it: everybody its rows name
        owners = list(dict.fromkeys(_WHO.get(str(s.get("owner")), ("a person", "负责人"))[0 if en else 1] for s in rows if s.get("status") != "covered"))
        owners = owners or [_WHO["logistics"][0 if en else 1]] if part else owners
        who = "" if not owners else (f" [{'not checked against the plan; ' if part else ''}confirm: {', '.join(owners)}]" if en else
                                     f"［{'排柜没有核对这一条，' if part else ''}请{'、'.join(owners)}确认］")
        figures = [x for x in (_plan_figure(s, made, lang) for s in rows) if x] if fits else []
        out[str(rows[0].get("id"))] = _comply(rows, record, figures, who, lang)
    return out


#: the figures a person checks, in reading order; the record holds more of them (Technical details)
_FIGURE = (("containers_used", "{} containers", "{} 个柜"), ("container_type", "type {}", "柜型 {}"), ("plan_container_type", "planned in {}", "按 {} 排"),
           ("pieces", "{} pieces", "{} 件"), ("cargo_net_kg", "{} kg net", "净重 {} kg"), ("crates", "{} crates", "{} 个箱"),
           ("stillages", "{} stillages", "{} 个架"), ("panels_per_unit", "up to {} panels each", "每个最多 {} 块"),
           ("limit_kg", "limit {} kg", "上限 {} kg"), ("heaviest_panel_kg", "heaviest panel {} kg", "最重的板 {} kg"),
           ("heaviest_unit_kg", "heaviest crate or stillage {} kg", "最重的箱或架 {} kg"), ("max_cargo_kg", "{} kg cargo", "装货 {} kg"), ("container_tare_kg", "{} kg empty container", "柜重 {} kg"),
           ("max_gross_kg", "{} kg in all", "总重 {} kg"), ("margin_kg", "{} kg to spare", "还有 {} kg"),
           ("vehicle_limit_kg", "vehicle limit {} kg", "车辆上限 {} kg"))


def _figures(figures: Dict[str, Any], lang: str) -> str:
    from packing_assistant.tender_packing_link import counted

    out = []
    for key, words_en, words_zh in _FIGURE:
        value = figures.get(key)
        if value in (None, "", []):
            continue
        if key == "cargo_net_kg" and figures.get("weight_basis") == "gross":
            words_en, words_zh = "{} kg gross", "毛重 {} kg"
        out.append((counted(words_en, value) if lang == "en" else words_zh).format(
            " / ".join(_exact(v) for v in value) if isinstance(value, list) else _exact(value)))
    return ("; " if lang == "en" else "；").join(out)


def statements_block(record: Dict[str, Any], stale: Iterable[str], lang: str) -> List[Dict[str, Any]]:
    from packing_assistant.tender_packing_link import KIND_TITLE

    again, out = set(stale), []
    replies = {code: reply_sentences(record, code) for code in ("en", lang)}
    for s in record.get("statements") or []:
        kind, status = str(s.get("kind")), str(s.get("status"))
        text = str(s.get("text") or "")
        zh = statement_zh(s, record) if lang == "zh" else ""
        if lang == "zh" and not zh:
            zh = f"{clause_name(s, 'zh')}：这一条只有英文说明：{text}"
        out.append({"id": s.get("id"), "clause": clause_name(s, lang),
                    "title": _TITLE[lang].get(kind) or KIND_TITLE.get(kind, kind.replace("_", " ")),
                    "status": status, "status_label": STATUS[lang].get(status, status),
                    "owner": str(s.get("owner") or "") if lang == "en" else _OWNER_ZH.get(str(s.get("owner")), str(s.get("owner") or "")),
                    "figure": _figures(s.get("figures") or {}, lang),
                    "text": text if lang == "en" else zh, "reply": replies[lang].get(str(s.get("id")), ""),
                    # on the Chinese page: the sentence for an English reply, else what the program says in English
                    "text_en": (replies["en"].get(str(s.get("id"))) or text) if lang == "zh" else "",
                    "quote": _short(clause_text(s, record), 900) if s.get("clause") else "",
                    "stale": s.get("id") in again})
    return out


# ---------------------------------------------------------------------------------------------------------
# what changed

_MOVED = (("containers_used", "containers", "柜数"), ("container_type", "container type", "柜型"), ("pieces", "pieces", "件数"),
          ("cargo_net_kg", "net mass (kg)", "净重（kg）"), ("max_gross_kg", "heaviest container (kg)", "最重一柜（kg）"),
          ("heaviest_panel_kg", "heaviest panel (kg)", "最重的板（kg）"), ("heaviest_unit_kg", "heaviest crate or stillage (kg)", "最重的箱或架（kg）"),
          ("limit_kg", "mass limit (kg)", "限重（kg）"))


def _clock(value: Any, lang: str) -> str:
    try:
        at = datetime.fromisoformat(str(value))
        at = at.astimezone() if at.tzinfo else at
    except (TypeError, ValueError):
        return ""
    return f"{at.day} {at:%b %Y, %H:%M}" if lang == "en" else f"{at.year} 年 {at.month} 月 {at.day} 日 {at:%H:%M}"


def changes_block(record: Dict[str, Any], compared: Optional[Dict[str, Any]], lang: str) -> Dict[str, Any]:
    """{"title", "lines", "tone"}. ``compared``: the earlier run ({"panel_list", "tender", "time"})."""
    en = lang == "en"
    ch = record.get("changes_since_previous")
    aside = record.get("earlier_run_not_used")
    if not ch and aside:
        # "there is no earlier run" to somebody who made one a minute ago
        name = aside.get("panel_list") if isinstance(aside, dict) else ""
        return {"title": "", "tone": "none", "lines": [
            (f"Both files are new, so this result is not compared with your earlier run{f' ({name})' if name else ''}. To see what a revision changes, run it with one of the "
             "earlier files: the new tender with the old list, or the new list with the old tender.") if en else
            (f"两份文件都是新的，所以没有和之前的结果{f'（{name}）' if name else ''}比较。想看改动影响哪几句，就只换一份：新的招标文件配原来的清单，或者新的清单配原来的招标文件。")]}
    if not ch:
        return {"title": "", "tone": "none", "lines": [
            "There is no earlier run with a plan to compare with. Upload a changed list, and the rows to check again turn yellow." if en else
            "之前没有排出过柜，没有可以比较的结果。换一份改过的清单再传，要重新核对的行会变黄。"]}
    compared = compared or {}
    name, when = compared.get("panel_list") or "", _clock(compared.get("time"), lang)
    title = (f"Compared with {name or 'your last run that had a plan'}{', ' + when if when else ''}" if en else
             f"和{'“' + name + '”' if name else '上一次排出的结果'}比较{'（' + when + '）' if when else ''}")
    changed = [i.get("input") for i in _dicts(ch.get("inputs_changed"))]
    lines: List[str] = []
    if "record" in changed:
        lines.append("The earlier result could not be read, so every row must be checked again." if en else "之前的结果读不出来，每一行都要重新核对。")
    if not record.get("plan"):
        lines.append("No plan was made this time, so the change could not be checked. Treat every row as not checked." if en else
                     "这次没有排出柜，所以没法判断改动的影响。每一行都要当作没有核对过。")
        return {"title": title, "tone": "stale", "lines": lines}
    moved: Dict[str, Tuple[Any, Any]] = {}
    for item in _dicts(ch.get("changed")):
        for key, pair in (item.get("figures") or {}).items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                moved.setdefault(key, (pair[0], pair[1]))
    figures = [f"{label_en if en else label_zh} {_exact(moved[k][0])} → {_exact(moved[k][1])}" for k, label_en, label_zh in _MOVED
               if k in moved and None not in moved[k] and not isinstance(moved[k][0], list) and not isinstance(moved[k][1], list)]
    what = [w for key, w in (("tender", "the tender" if en else "招标文件"), ("panel_list", "the panel list" if en else "清单")) if key in changed]
    if what:
        said = [f"Changed: {' and '.join(what)}" if en else f"改了{'、'.join(what)}"] + figures
        lines.append(("; " if en else "；").join(said) + ("." if en else "。"))
    elif not changed:
        lines.append("Both files are the same as before." if en else "两份文件都和上次一样。")
    elif figures:
        lines.append(("; " if en else "；").join(figures) + ("." if en else "。"))
    again = [str(x) for x in ch.get("needs_reconfirmation") or []]
    if again:
        lines.append(f"Check again: {', '.join(again)} (yellow in the table)." if en else f"要重新核对：{'、'.join(again)}（表里的黄色行）。")
    elif changed and compared.get("other_list"):
        lines.append(f"The figures are the same as for {name}." if en else f"数字和“{name}”那一次一样。")
    elif changed and not ch.get("unanswered_new") and not ch.get("withdrawn"):
        lines.append("No sentence of the reply is affected." if en else "回复里没有句子受影响。")

    def subject(w: Dict[str, Any]) -> str:
        kind, _, clause = str(w.get("key") or "").partition("@")
        clause = clause.split("#")[0]
        return f"{_TITLE[lang].get(kind, kind)}" + ("" if clause in ("", "none") else f" ({clause})" if en else f"（{clause}）")

    gone = _dicts(ch.get("withdrawn"))
    # (a subject that now stands under another clause has its new sentence among those to check)
    dropped = [w for w in gone if w.get("not_asked_any_more", not w.get("replaced_by"))]
    if dropped:
        names = [subject(w) for w in dropped]
        lines.append(f"Take out of your reply, the tender no longer asks for it: {'; '.join(names)}." if en else f"从回复里删掉，招标文件已经不要求：{'；'.join(names)}。")
    fresh = [str(x) for x in ch.get("unanswered_new") or []]
    if fresh:
        shown = [x if en else re.sub(r"^Clause\s+([0-9][0-9A-Za-z.()（）]*)$", r"第 \1 条", x) for x in fresh[:8]]
        lines.append((f"New in the tender, and no sentence answers it: {', '.join(shown)}{' ...' if len(fresh) > 8 else ''}. Read it yourself." if en else
                      f"招标文件新加了、回复里还没有答的：{'、'.join(shown)}{'……' if len(fresh) > 8 else ''}。请自己读一遍。"))
    if (again or gone) and compared:
        # one tender, the list of another floor: that floor's Word file is as good as before
        other = compared.get("other_list") and name
        lines.append((f"If this list replaces {name}, the Word file of that run is out of date." if other else "The Word file of the earlier run is out of date.")
                     if en else (f"如果这份清单是用来代替“{name}”的，那一次的 Word 文件就过期了，不要再用。" if other else "上一次的 Word 文件已经过期，不要再用。"))
    return {"title": title, "tone": "stale" if again or gone or fresh else "same", "lines": lines}


# ---------------------------------------------------------------------------------------------------------
# all of it, and the Word file

def unused_clauses(record: Dict[str, Any], lang: str, limit: int = 12) -> List[str]:
    """The clauses of the packing, transport and delivery chapters that no row of the table answers, with their text: a
    person reads them, the program did not use them."""
    skipped = _dicts(record.get("clauses_not_used"))
    out = [f"{clause_name(c, lang)}{': ' if lang == 'en' else '：'}“{_short(c.get('text'), 240)}”" for c in skipped[:limit]]
    if len(skipped) > limit:
        n = len(skipped) - limit
        out.append(f"and {n} more, in tender-packing-link.md" if lang == "en" else f"另有 {n} 条，见 tender-packing-link.md")
    return out


def build_view(record: Dict[str, Any], plan: Optional[Dict[str, Any]] = None, *, compared: Optional[Dict[str, Any]] = None,
               lang: str = "en") -> Dict[str, Any]:
    reading = reading_block(record, plan, lang)
    stale = (record.get("changes_since_previous") or {}).get("needs_reconfirmation") or []
    notes = []
    if not record.get("clauses"):
        notes.append("No packing or transport clause was found in the tender. If it has one, check that you uploaded the right part."
                     if lang == "en" else "招标文件里没有找到包装或运输条款。如果原文里有，请检查传的是不是对应的那一部分。")
    return {"headline": headline(record, plan, reading, lang), "basis": basis_lines(record, plan, lang), "notes": notes,
            "unused": unused_clauses(record, lang),
            "reading": {k: reading[k] for k in ("facts", "sample", "rows_not_used", "rows_missing", "assumptions", "to_check", "problems")},
            "statements": statements_block(record, stale, lang), "changes": changes_block(record, compared, lang)}


_WORD = {
    "en": {"title": "Logistics section of the tender reply (draft)",
           "draft": "Draft made by Civil Buddy. A person checks it before it goes out.",
           "paste": "Sentences for your reply", "paste_note": "Copy what you need. [confirm: ...] names who has to check the sentence before it is sent; take the brackets out afterwards.",
           "no_paste": "There is no sentence to copy yet. See the points below.",
           "company": "Company", "fill_company": "[TO FILL: your company]", "tender": "Tender", "list": "Panel list", "result": "Result", "basis": "What the count rests on", "sample": "Some rows as the program read them: compare them with your list",
           "read": "Read from the list", "unused": "Clauses to read yourself (the program did not use them)", "not_used": "Rows not used", "assumed": "Assumed", "problems": "To fix in the list", "reply": "For your own use: what the program checked, and what is open",
           "table": "Clause table", "head": ("No.", "Tender clause", "What the tender says", "Subject", "Status", "Who", "Plan figure"),
           "colon": ": ", "none": "none"},
    "zh": {"title": "投标回复：物流部分（草稿）",
           "draft": "由 Civil Buddy 写出的草稿，要由人核对后才能发出。",
           "paste": "可以放进标书的句子", "paste_note": "需要哪句复制哪句。［请……确认］写明这句话发出之前要由谁核对，核对完把括号删掉。",
           "no_paste": "现在还没有可以复制的句子，请先处理下面几条。",
           "company": "公司", "fill_company": "[待填：你们公司的名称]", "tender": "招标文件", "list": "构件清单", "result": "结果", "basis": "柜数的依据", "sample": "程序读到的几行：请和你的清单对一下",
           "read": "从清单读到的内容", "unused": "请自己读一遍的条款（程序没有用到）", "not_used": "没有用到的行", "assumed": "程序的假设", "problems": "清单里要改的地方", "reply": "内部核对用：程序查了什么，还有什么没定",
           "table": "条款对照表", "head": ("序号", "招标条款", "招标文件原文", "内容", "状态", "谁来定", "排柜数字"),
           "colon": "：", "none": "无"},
}


def logistics_docx(record: Dict[str, Any], view: Dict[str, Any], *, tender: str, panel_list: str, lang: str = "en",
                   company: str = "") -> bytes:
    """The logistics section and the clause table as a Word file, to copy into one's own reply."""
    from packing_assistant.bidbook.word_file import WordFile

    w = _WORD[lang]
    colon = w["colon"]
    doc = WordFile(w["title"])
    doc.paragraph(w["draft"])
    for label, value in ((w["company"], company or w["fill_company"]), (w["tender"], tender), (w["list"], panel_list)):
        doc.paragraph(value, lead=label + colon)
    doc.heading(w["result"])
    doc.paragraph(view["headline"]["text"] + ("." if lang == "en" and not view["headline"]["text"].endswith(".") else ""), lead="")
    doc.paragraph(view["headline"]["next"])
    if view["basis"]:
        doc.heading(w["basis"], 2)
        for line in view["basis"]:
            doc.bullet(line)
    changes = view["changes"]
    if changes["title"]:
        doc.paragraph(" ".join(changes["lines"]) if lang == "en" else "".join(changes["lines"]), lead=changes["title"] + colon)
    doc.heading(w["paste"])
    ready = [s["reply"] for s in view["statements"] if s.get("reply")]
    doc.paragraph(w["paste_note"] if ready else w["no_paste"])
    if any("[translate: " in sentence for sentence in ready):
        doc.paragraph("[translate: ...] holds the tender's own words in Chinese: the program does not translate them.")
    for sentence in ready:
        doc.paragraph(sentence)
    doc.heading(w["reply"])
    for s in view["statements"]:
        doc.paragraph(s["text"], lead=f"{s['id']} {s['title']}{colon}")
    if view["unused"]:
        doc.heading(w["unused"], 2)
        for line in view["unused"]:
            doc.bullet(line)
    doc.heading(w["read"])
    for label, value in view["reading"]["facts"]:
        doc.bullet(f"{label}{colon}{value}")
    if view["reading"]["sample"]:
        doc.heading(w["sample"], 2)
        for line in view["reading"]["sample"]:
            doc.bullet(line)
    for key, label in (("problems", w["problems"]), ("rows_not_used", w["not_used"]), ("assumptions", w["assumed"])):
        if view["reading"][key]:
            doc.heading(label, 2)
            for line in view["reading"][key]:
                doc.bullet(line)
    doc.landscape()
    doc.heading(w["table"])
    doc.table(w["head"], [(s["id"], s["clause"], _short(s["quote"], 700) or w["none"], s["title"],
                           s["status_label"] + (f" / {STATUS[lang]['stale']}" if s["stale"] else ""), s["owner"], s["figure"])
                          for s in view["statements"]], (5, 10, 36, 14, 11, 10, 20))
    return doc.to_bytes()
