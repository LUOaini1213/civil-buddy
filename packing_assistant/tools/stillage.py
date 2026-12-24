"""Upright stillages: several facade panels standing side by side in one steel frame.

Used only when the caller asks for it: packing_options["panel_stillage"] = {"max_gross_kg", "panels_per_stillage",
"max_panels", "source", "holder"}. panels_per_stillage is the number a person wants, max_panels the most a tender allows. Without the option nothing here runs and the engine keeps its crates.

holder "crate": the tender wants timber crates. Large flat panels stand upright in those as well, so the same model plans them and only
the word changes: whether a clause was read as "crate" or as "stillage" must not decide whether 206 panels take 46 containers or 14.

The model, on purpose simple and on the cautious side (it may ask for one container too many, not one too few):

1. A panel stands on its long edge: its longest side runs along the frame, its middle side is the height, its
   thickness goes across the frame.
2. Across the frame: 60 mm of frame on each side, and 30 mm beside every panel (rubber, clamp, protective film).
3. A frame is 1,150 mm wide, the half-container module of the knowledge base, so two stand side by side in the
   2,352 mm of a container. Only when a person names a number of panels that needs more width is the frame wider, and
   then it stands alone in the width.
4. A frame is as long as its longest panel plus 200 mm, and as high as its highest panel plus 200 mm (base 150 mm, top
   50 mm). It goes through the door standing up, 100 mm clear of the door head for the lift.
5. The empty frame is taken as 100 kg plus 75 kg per metre of length, rounded up to 10 kg (430 kg for a 4.4 m frame).
   The knowledge base has 180 kg for its 4 m steel crate and 251 kg for the 6 m one; a frame that carries glass upright
   is heavier, so the higher figure is used.
6. Loaded, a frame stays within max_gross_kg; without a limit from the tender 2,500 kg is assumed.
7. Nothing stands on a frame, and frames stand lengthways, 30 mm apart, centred in the container.

The repository has the inside size and the payload of each container type, but no door openings. The figures below are
the smallest openings ISO 1496-1 allows; most containers are a little higher and wider.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

DOOR_OPENING_MM: Dict[str, Tuple[int, int]] = {
    # container type: (width, height)
    "20GP": (2286, 2261),
    "40GP": (2286, 2261),
    "40HQ": (2286, 2566),
    "45HQ": (2286, 2566),
}
DOOR_CLEARANCE_MM = 100
FRAME_WIDTH_MM = 1150
FRAME_SIDE_MM = 60
PANEL_GAP_MM = 30
FRAME_END_MM = 100
FRAME_BASE_MM = 150
FRAME_TOP_MM = 50
UNIT_GAP_MM = 30
DEFAULT_MAX_GROSS_KG = 2500.0
MAX_PANELS_PER_STILLAGE = 30
#: Panels share a frame when their long sides, and their heights, differ by no more than this.
SAME_FRAME_MM = 500

STILLAGE_BOX_TYPE = "Upright stillage"
STILLAGE_TAG = "upright_stillage"

#: A flat panel: thin against its two other sides. Anything else (mullions, brackets, boxes of screws) stays in crates.
_PANEL_MIN_HEIGHT_MM = 300.0
_PANEL_MAX_THICK_MM = 500.0
_PANEL_MIN_RATIO = 2.0
#: A row that calls itself a panel may be as thick as a frame takes: an L-shaped corner panel is 1500 x 600 and stands too.
_NAMED_PANEL_MAX_THICK_MM = float(FRAME_WIDTH_MM - 2 * FRAME_SIDE_MM - 2 * PANEL_GAP_MM)
#: What a facade panel is called. (A "control panel" is a cabinet and an "空调单元" a machine: the goods words go first.)
_PANEL_NOUNS = re.compile(r"(?<![a-z])(?:panels?|panes?|unitised|unitized|spandrels?|IGUs?|DGUs?|glass|glazing|glazed|cladding|windows?|vision|lites?|"
                          r"curtain[\s-]*wall|fa[cç]ades?|shadow[\s-]*box(?:es)?|(?:corner|edge|CW)\s+(?:units?|modules?|elements?))(?![a-z])"
                          r"|板块|单元板|单元体|单元|面板|墙板|铝板|玻璃|幕墙|窗|开启扇", re.I)
#: Goods that keep their own way up. A crate of brackets of 1200 x 800 x 400 has the shape of a panel and is none.
_GOODS_WORDS = re.compile(r"(?<![a-z])(?:crates?|cartons?|ctns?|cases?|box(?:es)?|pallets?|plts?|kits?|bundles?|packs?|drums?|rolls?|brackets?|anchors?|channels?|"
                          r"bolts?|screws?|fixings?|fasteners?|clips?|fittings?|hinges?|handles?|shims?|angles?|slabs?|mullions?|transoms?|profiles?|"
                          r"extrusions?|gaskets?|sealants?|silicones?|accessories|hardware|spares?|loose|samples?|tools?|machines?|trolleys?|cabinets?|"
                          r"control|electrical|distribution|switch\w*|motors?|gondolas?|AHUs?|air[\s-]*condition\w*|generators?|batter(?:y|ies)|paints?|"
                          r"liquids?|chemicals?)(?![a-z])"
                          r"|箱|托盘|支座|支架|埋件|螺栓|螺丝|型材|立柱|横梁|胶条|密封胶|硅胶|配件|五金|工具|样品|散件|空调|控制|电源|配电|机|设备|吊篮|电池|油漆|涂料", re.I)
#: "Panel with fixing brackets", "板块（含支座）": what comes along is not what the row is.
_ALONG = re.compile(r"(?<![a-z])(?:with|w/|incl\w*\.?|complete\s+with|c/w)(?![a-z]).*$|[（(]?(?:含|带|附|连).*$", re.I)
_SHADOW_BOX = re.compile(r"shadow[\s-]*box(?:es)?", re.I)
#: An L-shaped corner unit (900 x 900 in plan) is as thick as it is high on its frame, and stands on one all the same.
_CORNER = re.compile(r"(?<![a-z])(?:corner|return|L[\s-]?shaped?)(?![a-z])|90\s*(?:deg|°)|转角|阴角|阳角|L\s?[形型]", re.I)
_GOODS_MIN_RATIO = 3.0
#: A name that says neither ("Rockwool", "Item 7 east"): only the proportions of a panel make it one, and it is said.
_UNKNOWN_MAX_THICK_MM = 220.0
_UNKNOWN_MIN_RATIO = 4.0
_UNKNOWN_MIN_FACE_M2 = 1.5
#: Rows with a bare mark ("CTN-01") that are thicker than most panels are named for a person as well.
_MARK_NAMED_FROM_MM = 300.0


def stillage_options(packing_options: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The option as the engine uses it, or None when it was not given. A limit that is no positive number is not a
    limit; it is replaced by the assumed one and the text says that it is assumed."""
    raw = (packing_options or {}).get("panel_stillage")
    if not isinstance(raw, dict):
        return None
    try:
        limit = float(raw.get("max_gross_kg") or 0)
    except (TypeError, ValueError):
        limit = 0.0
    if not math.isfinite(limit) or limit <= 0:
        limit = 0.0
    return {
        "max_gross_kg": limit or DEFAULT_MAX_GROSS_KG,
        "max_gross_assumed": not limit,
        "panels_per_stillage": _panel_number(raw.get("panels_per_stillage")),
        "max_panels": _panel_number(raw.get("max_panels")),
        "source": str(raw.get("source") or ""),
        "holder": "crate" if raw.get("holder") == "crate" else "stillage",
    }


def _panel_number(value: Any) -> Optional[int]:
    """A whole number of panels one frame can hold, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return int(number) if number == int(number) and 1 <= number <= MAX_PANELS_PER_STILLAGE else None
    except (TypeError, ValueError, OverflowError):
        return None


def _sides(m: Dict[str, Any]) -> Tuple[float, float, float]:
    """Long side, height standing on it, thickness."""
    dims = m.get("外尺寸_mm") or {}
    sides = sorted((float(m.get(k) or dims.get(cn) or 0)
                    for k, cn in (("length_mm", "长"), ("width_mm", "宽"), ("height_mm", "高"))), reverse=True)
    return sides[0], sides[1], sides[2]


def panel_by(m: Dict[str, Any], sizes: Sequence[Tuple[float, float, float]] = ()) -> str:
    """Why a row is a flat panel that stands in a stillage, or "" when it keeps its own way up in a crate.

    "name": it calls itself one, also an L-shaped corner panel. "size": it has the size of the named panels of its list
    (``sizes``). "mark": the row has nothing but a mark, and the shape of a panel. "shape": its name says something else
    ("Glass G1"), and it has the proportions of a panel; packaging_model names these rows. A "bracket crate" is never
    tipped on its edge, whatever its shape."""
    long, high, thick = _sides(m)
    if high < _PANEL_MIN_HEIGHT_MM or thick <= 0:
        return ""
    name, ident = str(m.get("name") or "").strip(), str(m.get("id") or "").strip()
    said = " ".join([_ALONG.sub("", name) or name, ident, *(str(m.get(k) or "") for k in ("category", "spec", "规格"))])
    noun, goods = bool(_PANEL_NOUNS.search(said)), bool(_GOODS_WORDS.search(_SHADOW_BOX.sub(" ", said)))
    if noun and not goods and _CORNER.search(said) and thick <= _NAMED_PANEL_MAX_THICK_MM:
        return "name"
    if high < _PANEL_MIN_RATIO * thick:
        return ""
    if goods:
        return "name" if noun and thick <= _PANEL_MAX_THICK_MM and high >= _GOODS_MIN_RATIO * thick else ""
    if noun:
        return "name" if thick <= _NAMED_PANEL_MAX_THICK_MM else ""
    if any(all(abs(mine - other) <= 0.05 * other for mine, other in zip((long, high, thick), size)) for size in sizes):
        return "size"
    if name == ident or not re.search(r"[A-Za-z]{4}|[\u3400-\u9fff]", name):
        return ("mark" if thick < _MARK_NAMED_FROM_MM else "shape") if thick <= _PANEL_MAX_THICK_MM else ""
    return ("shape" if thick <= _UNKNOWN_MAX_THICK_MM and high >= _UNKNOWN_MIN_RATIO * thick
            and long * high / 1e6 >= _UNKNOWN_MIN_FACE_M2 else "")


def is_flat_panel(m: Dict[str, Any]) -> bool:
    return bool(panel_by(m))


def split_panels(materials: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(the rows that stand in stillages, the others), each in the order of the list."""
    sizes = list(dict.fromkeys(_sides(m) for m in materials if panel_by(m) == "name"))
    panels, others = [], []
    for m in materials:
        why = panel_by(m, sizes)
        panels.append({**m, "panel_by": why}) if why else others.append(m)
    return panels, others


def frame_tare_kg(length_mm: float) -> float:
    return math.ceil((100.0 + 75.0 * float(length_mm) / 1000.0) / 10.0 - 1e-9) * 10.0


def _round_up(value: float, step: float) -> float:
    return math.ceil(value / step - 1e-9) * step


def frame_length_mm(panel_long_mm: float) -> float:
    return _round_up(panel_long_mm + 2 * FRAME_END_MM, 10)


def frame_height_mm(panel_high_mm: float) -> float:
    return _round_up(panel_high_mm + FRAME_BASE_MM + FRAME_TOP_MM, 10)


def needed_width_mm(thicknesses: Sequence[float]) -> float:
    """Frame width for these panels: both frame sides, every panel, and a gap beside each."""
    return 2 * FRAME_SIDE_MM + sum(thicknesses) + (len(thicknesses) + 1) * PANEL_GAP_MM


def door_opening_mm(container_type: str) -> Tuple[int, int]:
    return DOOR_OPENING_MM.get(str(container_type).upper(), DOOR_OPENING_MM["20GP"])


def widest_frame_mm(container_type: str) -> float:
    return door_opening_mm(container_type)[0] - DOOR_CLEARANCE_MM


def highest_frame_mm(container_type: str) -> float:
    return door_opening_mm(container_type)[1] - DOOR_CLEARANCE_MM


def _payload_kg(container_type: str) -> float:
    from packing_assistant.knowledge import container_inner_mm

    spec = container_inner_mm()
    return float((spec.get(str(container_type).upper()) or spec["40HQ"])["max_load_kg"])


def _inner(container_type: str) -> Tuple[float, float, float]:
    from packing_assistant.knowledge import container_inner_mm

    spec = container_inner_mm()
    one = spec.get(str(container_type).upper()) or spec["40HQ"]
    return float(one["L"]), float(one["W"]), float(one["H"])


def piece_refusal(kind: str, pieces: Sequence[Tuple[str, float]], container_type: str, **figures: Any) -> Dict[str, Any]:
    """The mark on a box that must not be planned; cargo_conservation.physical_split_issues turns it into a question.
    pieces: (row id, its mass in kg or its size in mm) for every row that is over the limit."""
    return {"kind": kind, "container_type": str(container_type).upper(), "pieces": [list(p) for p in pieces], **figures}


class _Unit:
    __slots__ = ("panels", "long", "high", "kg", "width_cap")

    def __init__(self) -> None:
        self.panels: List[Tuple[int, Dict[str, Any], float]] = []  # (row index, row, kg of one panel)
        self.long = 0.0
        self.high = 0.0
        self.kg = 0.0
        self.width_cap = math.inf

    def thicknesses(self) -> List[float]:
        return [_sides(m)[2] for _i, m, _kg in self.panels]


def limits_against(wanted: int, long: float, thick: float, kg: float, max_gross_kg: float, container_type: str) -> List[str]:
    """What stands against this number of such panels in one frame: "mass", "width", both or nothing."""
    out = []
    if wanted > 1 and wanted * kg + frame_tare_kg(frame_length_mm(long)) > max_gross_kg + 1e-6:
        out.append("mass")
    if needed_width_mm([thick] * wanted) > widest_frame_mm(container_type) + 1e-6:
        out.append("width")
    return out


def _goes_in(unit: _Unit, m: Dict[str, Any], kg: float, width_cap: float, opts: Dict[str, Any]) -> bool:
    long, high, thick = _sides(m)
    if abs(unit.long - long) > SAME_FRAME_MM or abs(unit.high - high) > SAME_FRAME_MM:
        return False
    if any(most and len(unit.panels) >= most for most in (opts["panels_per_stillage"], opts["max_panels"])):
        return False
    if needed_width_mm(unit.thicknesses() + [thick]) > min(unit.width_cap, width_cap) + 1e-6:
        return False
    return unit.kg + kg + frame_tare_kg(frame_length_mm(max(unit.long, long))) <= opts["max_gross_kg"] + 1e-6


def stillage_boxes(materials: Sequence[Dict[str, Any]], packing_options: Optional[Dict[str, Any]],
                   container_type: str) -> List[Dict[str, Any]]:
    """The flat panels of the list as loaded stillages, in the box form the loader reads.

    Equal panels are one group and keep the order of the list, so neighbouring rows stay in neighbouring frames. Then
    first fit, longest panels first."""
    from packing_assistant.adapters import material_quantity

    opts = stillage_options(packing_options)
    if not opts:
        return []
    groups: Dict[Tuple[float, ...], List[Tuple[int, Dict[str, Any], float]]] = {}
    for index, m in enumerate(materials):
        qty = max(material_quantity(m), 1)
        total = float(m.get("total_weight_kg") or 0) or float(m.get("weight_kg") or 0) * qty
        kg = total / qty
        groups.setdefault((*_sides(m), round(kg, 3)), []).extend((index, m, kg) for _ in range(qty))

    # a number above the one the tender allows is not wanted any more: the program's own frame then takes up to what is allowed. (6 typed, 5
    # allowed: five in a wide frame that stands alone took 4 containers, four in the usual frame take 2)
    wanted = opts["panels_per_stillage"]
    wanted = None if wanted and opts["max_panels"] and wanted > opts["max_panels"] else wanted
    units: List[_Unit] = []
    for key in sorted(groups, key=lambda k: (-k[0], -k[1], -k[2], -k[3])):
        long, high, thick, each = key
        # the number a person named may take a wider frame; where it breaks a limit, the program's own frame is used
        against = limits_against(wanted, long, thick, each, opts["max_gross_kg"], container_type) if wanted else []
        width_cap = widest_frame_mm(container_type) if wanted and not against else float(FRAME_WIDTH_MM)
        # frames longer by more than the tolerance cannot take this group nor any later one
        candidates = [u for u in units if u.long - long <= SAME_FRAME_MM]
        at = 0
        for index, m, kg in groups[key]:
            # equal panels: a frame that refused one refuses all, so the search never goes back
            while at < len(candidates) and not _goes_in(candidates[at], m, kg, width_cap, opts):
                at += 1
            if at == len(candidates):
                candidates.append(_Unit())
                units.append(candidates[at])
            target = candidates[at]
            target.panels.append((index, m, kg))
            target.long, target.high = max(target.long, long), max(target.high, high)
            target.kg += kg
            target.width_cap = min(target.width_cap, width_cap)
    return [_box(unit, number, opts, container_type) for number, unit in enumerate(units, 1)]


def _box(unit: _Unit, number: int, opts: Dict[str, Any], container_type: str) -> Dict[str, Any]:
    length, height = frame_length_mm(unit.long), frame_height_mm(unit.high)
    need = needed_width_mm(unit.thicknesses())
    width = float(FRAME_WIDTH_MM) if need <= FRAME_WIDTH_MM else _round_up(need, 10)
    tare = frame_tare_kg(length)
    gross = unit.kg + tare
    lines: Dict[int, List[Any]] = {}
    for index, m, kg in unit.panels:
        line = lines.setdefault(index, [m, 0, 0.0])
        line[1] += 1
        line[2] += kg
    content = []
    for m, qty, kg in lines.values():
        long, high, thick = _sides(m)
        content.append({
            "material_id": str(m.get("id") or ""), "source_material_id": str(m.get("id") or ""), "split_of": 1,
            "name": str(m.get("name") or m.get("id") or ""), "quantity": qty, "weight_kg": round(kg, 3),
            "outer_size_mm": {"length": long, "width": thick, "height": high},
            **({"panel_by": "shape"} if m.get("panel_by") == "shape" else {}),
        })
    outer_m3 = length * width * height / 1e9
    panel_m3 = sum(c["quantity"] * c["outer_size_mm"]["length"] * c["outer_size_mm"]["width"] * c["outer_size_mm"]["height"]
                   for c in content) / 1e9
    over_limit = gross > opts["max_gross_kg"] + 1e-6
    box = {
        "box_id": f"ST-{number:03d}",
        "box_type": STILLAGE_BOX_TYPE,
        "base_box_type": "stillage",
        "outer_size_mm": {"length": length, "width": width, "height": height},
        "net_weight_kg": round(unit.kg, 3),
        "gross_weight_kg": round(gross, 2),
        "content": content,
        "contents": content,
        "special_attributes": [STILLAGE_TAG],
        "reinforcement": "",
        # the frame itself is not calculated here: a person designs or chooses it
        "structure_conclusion": "待详设",
        "content_m3": round(panel_m3, 6),
        "outer_m3": round(outer_m3, 6),
        "crate_fill_ratio": round(min(panel_m3 / outer_m3, 1.0), 4),
        # nothing stands on a stillage and the gaps in it stay empty: it books its whole outer size
        "booking_volume_m3": round(outer_m3, 6),
        "customized_outer": True,
        "content_max_length_mm": unit.long,
        "stackable": False,
        "prefer_bottom": True,
        "max_stack_layers": 1,
        "allowRotate": False,
        "two_row_ok": width <= FRAME_WIDTH_MM,
        "fits_container": True,
        "stillage": {"panels": len(unit.panels), "tare_kg": tare, "over_limit": over_limit},
    }
    if height > highest_frame_mm(container_type) + 1e-6:
        box["fits_container"] = False
        box["cannot_load"] = piece_refusal(
            "too_high_upright", _over(lines, 1, lambda mm: frame_height_mm(mm) > highest_frame_mm(container_type)), container_type,
            limit_mm=highest_frame_mm(container_type), door_mm=door_opening_mm(container_type)[1],
            other_types=[t for t in sorted(DOOR_OPENING_MM) if height <= highest_frame_mm(t) and length <= _inner(t)[0]])
    elif length > _inner(container_type)[0] + 1e-6:
        box["fits_container"] = False
        box["cannot_load"] = piece_refusal(
            "too_long_in_frame", _over(lines, 0, lambda mm: frame_length_mm(mm) > _inner(container_type)[0]), container_type,
            limit_mm=_inner(container_type)[0],
            other_types=[t for t in sorted(DOOR_OPENING_MM) if length <= _inner(t)[0] and height <= highest_frame_mm(t)])
    return box


def _over(lines: Dict[int, List[Any]], side: int, over: Any) -> List[Tuple[str, float]]:
    return [(str(m.get("id") or ""), _sides(m)[side]) for m, _qty, _kg in lines.values() if over(_sides(m)[side])]


def is_stillage(box: Dict[str, Any]) -> bool:
    return isinstance(box.get("stillage"), dict)


# ---- loading: two lanes of frames along the container ----------------------------------------------------------------

class _Load:
    """One container while it is filled: frames that take the whole width first, then two lanes."""

    def __init__(self, inner_length: float, payload: float) -> None:
        self.free = inner_length
        self.payload = payload
        self.kg = 0.0
        self.wide: List[Dict[str, Any]] = []
        self.lanes: List[List[Dict[str, Any]]] = [[], []]
        self.used = [0.0, 0.0]  # millimetres of each lane, gaps included
        self.lane_kg = [0.0, 0.0]

    def _room(self, lane: int) -> float:
        return self.free - self.used[lane]

    def add(self, box: Dict[str, Any]) -> bool:
        kg = float(box["gross_weight_kg"])
        length = float(box["outer_size_mm"]["length"])
        if self.kg + kg > self.payload + 1e-6:
            return False
        if box["outer_size_mm"]["width"] > FRAME_WIDTH_MM:
            if self.lanes[0] or self.lanes[1] or length > self.free + 1e-6:
                return False
            self.wide.append(box)
            self.free -= length + UNIT_GAP_MM
        else:
            fits = [i for i in (0, 1) if length <= self._room(i) + 1e-6]
            if not fits:
                return False
            # the emptier lane first, so that the two sides weigh about the same
            lane = min(fits, key=lambda i: (self.lane_kg[i], self.used[i], i))
            self.lanes[lane].append(box)
            self.used[lane] += length + UNIT_GAP_MM
            self.lane_kg[lane] += kg
        self.kg += kg
        return True


def _middle_out(boxes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The heaviest in the middle of the lane, the lighter ones towards both ends."""
    out: List[Dict[str, Any]] = []
    for i, box in enumerate(sorted(boxes, key=lambda b: -float(b["gross_weight_kg"]))):
        out.append(box) if i % 2 else out.insert(0, box)
    return out


def load_stillages(boxes: Sequence[Dict[str, Any]], *, container_type: str,
                   max_containers: int) -> Dict[str, Any]:
    """Stillages, and the crates of the same list if there are any, into containers. The plan has the form of
    bin3d.pack_boxes_api. No search over the number of containers is needed: each container is filled in turn."""
    from packing_assistant.runtime.cancel import check as cancel_check
    from packing_assistant.tools.bin3d import (
        Bin3D, Item3D, Placement3D, _add_points, _attach_layout_quality, _attach_plan_cog, get_active_policy,
        policy_from_options, set_active_policy, try_place)

    ctype = str(container_type).upper()
    inner_l, inner_w, inner_h = _inner(ctype)
    payload = _payload_kg(ctype)
    frames = sorted((b for b in boxes if is_stillage(b)),
                    key=lambda b: (b["outer_size_mm"]["width"] <= FRAME_WIDTH_MM, -b["outer_size_mm"]["length"],
                                   -float(b["gross_weight_kg"])))
    loads: List[_Load] = []
    unpacked: List[str] = []
    for box in frames:
        cancel_check()
        if any(load.add(box) for load in loads):
            continue
        load = _Load(inner_l, payload)
        if len(loads) < max_containers and load.add(box):
            loads.append(load)
        else:
            unpacked.append(str(box["box_id"]))

    has_crates = any(not is_stillage(b) for b in boxes)
    bins: List[Any] = []
    for number, load in enumerate(loads, 1):
        one = Bin3D(L=int(inner_l), W=int(inner_w), H=int(inner_h), max_load_kg=payload, container_no=number)
        bins.append(one)
        lane_length = max([u - UNIT_GAP_MM for u in load.used if u] or [0.0])
        wide_length = sum(b["outer_size_mm"]["length"] + UNIT_GAP_MM for b in load.wide)
        start = max((inner_l - (wide_length - (0 if lane_length else UNIT_GAP_MM) + lane_length)) / 2.0, 0.0)
        side = (inner_w - 2 * FRAME_WIDTH_MM - UNIT_GAP_MM) / 2.0
        spots: List[Tuple[Dict[str, Any], float, float]] = []
        x = start
        for box in _middle_out(load.wide):
            spots.append((box, x, (inner_w - box["outer_size_mm"]["width"]) / 2.0))
            x += box["outer_size_mm"]["length"] + UNIT_GAP_MM
        for lane, used in enumerate(load.used):
            at = x + (lane_length - (used - UNIT_GAP_MM)) / 2.0 if used else x
            # a container with one lane in use carries it in the middle of its width, unless crates go beside it
            y = side + lane * (FRAME_WIDTH_MM + UNIT_GAP_MM) if load.lanes[1] or has_crates else (inner_w - FRAME_WIDTH_MM) / 2.0
            for box in _middle_out(load.lanes[lane]):
                spots.append((box, at, y))
                at += box["outer_size_mm"]["length"] + UNIT_GAP_MM
        for box, bx, by in spots:
            size = box["outer_size_mm"]
            pl = Placement3D(box_id=str(box["box_id"]), x=int(bx), y=int(by), z=0, dx=int(size["length"]),
                             dy=int(size["width"]), dz=int(size["height"]), container_no=number, layer=1,
                             stackable=False, max_stack_layers=1)
            setattr(pl, "weight_kg", float(box["gross_weight_kg"]))
            one.placements.append(pl)
            one.add_weight(float(box["gross_weight_kg"]))
            _add_points(one, pl.x, pl.y, pl.z, pl.dx, pl.dy, pl.dz)

    crates = sorted((b for b in boxes if not is_stillage(b)),
                    key=lambda b: (-float(b["outer_size_mm"]["length"]), -float(b.get("gross_weight_kg") or 0)))
    if crates:
        before = get_active_policy()
        set_active_policy(policy_from_options({"clearance_mm": UNIT_GAP_MM, "prefer_stack": True, "cog_aware": False}))
        try:
            for box in crates:
                size = box["outer_size_mm"]
                gross = float(box.get("gross_weight_kg") or 0)
                item = Item3D(box_id=str(box["box_id"]), dx=int(round(size["length"])), dy=int(round(size["width"])),
                              dz=int(round(size["height"])), weight_kg=gross, allow_rotate=True, no_tip=True,
                              stackable=bool(box.get("stackable")), prefer_bottom=bool(box.get("prefer_bottom")),
                              max_stack_layers=box.get("max_stack_layers"), max_top_load_kg=gross * 1.5 or None)
                if any(try_place(one, item) for one in bins):
                    continue
                one = Bin3D(L=int(inner_l), W=int(inner_w), H=int(inner_h), max_load_kg=payload, container_no=len(bins) + 1)
                if len(bins) < max_containers and try_place(one, item):
                    bins.append(one)
                else:
                    unpacked.append(item.box_id)
        finally:
            set_active_policy(before)

    volume = inner_l * inner_w * inner_h
    layout, per = [], []
    for one in bins:
        filled = floor = 0.0
        for p in one.placements:
            filled += float(p.dx) * p.dy * p.dz
            floor += float(p.dx) * p.dy if p.z == 0 else 0.0
            layout.append({"box_id": p.box_id, "container_no": one.container_no, "position": {"x": p.x, "y": p.y, "z": p.z},
                           "size": {"dx": p.dx, "dy": p.dy, "dz": p.dz}, "rotation": "LWH", "layer": p.layer})
        per.append({"container_no": one.container_no, "volume_utilization": round(filled / volume, 4),
                    "floor_utilization": round(floor / (inner_l * inner_w), 4), "boxes": len(one.placements),
                    "load_kg": round(one.used_weight, 1), "solid_volume_m3": round(filled / 1e9, 4)})
    used = len(bins)
    solid = sum(p["solid_volume_m3"] for p in per)
    plan = {
        "container_type": ctype,
        "containers_used": used,
        "space_utilization": round(solid * 1e9 / (volume * max(used, 1)), 4),
        "weight_utilization": round(sum(p["load_kg"] for p in per) / (payload * max(used, 1)), 4),
        "space_utilization_best_container": max((p["volume_utilization"] for p in per), default=0.0),
        "floor_utilization_avg": round(sum(p["floor_utilization"] for p in per) / max(used, 1), 4),
        "per_container": per,
        "volume_basis": "solid_outer_aabb",
        "cargo_solid_volume_m3": round(solid, 4),
        "container_inner_volume_m3": round(volume / 1e9, 4),
        "can_fit": bool(layout) and not unpacked,
        "layout": layout,
        "unpacked_box_ids": unpacked,
        "message": "all units placed" if not unpacked else f"{len(unpacked)} units not placed",
        "engine": "stillage-lanes",
        "stacking": {"stacked_placements": sum(1 for p in layout if p["position"]["z"] > 0), "clearance_mm": UNIT_GAP_MM},
    }
    return _attach_layout_quality(_attach_plan_cog(plan, list(boxes), ctype), list(boxes))


# ---- what a person reads ------------------------------------------------------------------------------------------------

def _n(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _range(low: float, high: float, digits: int = 0) -> str:
    a, b = f"{low:,.{digits}f}", f"{high:,.{digits}f}"
    return a if a == b else f"{a} to {b}"


def _names(ids: Sequence[str], limit: int = 6) -> str:
    unique = list(dict.fromkeys(i for i in ids if i))
    return ", ".join(unique[:limit]) + (f" and {len(unique) - limit} more" if len(unique) > limit else "")


def _pieces_in(box: Dict[str, Any]) -> int:
    return sum(int(c.get("quantity") or 1) for c in box.get("contents") or box.get("content") or [])


def _stacked(plan: Optional[Dict[str, Any]]) -> int:
    """How many crates of the plan stand on another one."""
    return sum(1 for p in (plan or {}).get("layout") or [] if float((p.get("position") or {}).get("z") or 0) > 0)


def packaging_model(boxes: Sequence[Dict[str, Any]], packing_options: Optional[Dict[str, Any]] = None,
                    container_type: str = "40HQ", plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """How the goods are packed, for the sentence next to the container count.

    panels_per_unit and tare_kg_each are the largest figures of any unit; *_min has the smallest. max_gross_kg is the
    limit the units were filled to, None for crates."""
    frames = [b for b in boxes if is_stillage(b)]
    model = (_stillage_model(frames, [b for b in boxes if not is_stillage(b)], packing_options, container_type)
             if frames else _crate_model(list(boxes), plan, container_type))
    stacked = _stacked(plan)
    model["stacked"] = stacked
    if stacked:
        model["text"] += f" {_n(stacked, 'crate')} stand{'s' if stacked == 1 else ''} on another one."
    elif (packing_options or {}).get("no_stacking") and len(frames) < len(boxes):
        model["text"] += " No crate stands on another one, as the tender asks."
    return model


def _stillage_model(frames: List[Dict[str, Any]], crates: List[Dict[str, Any]], packing_options: Optional[Dict[str, Any]],
                    container_type: str) -> Dict[str, Any]:
    opts = stillage_options(packing_options) or stillage_options({"panel_stillage": {}})
    ctype = str(container_type).upper()
    counts = [b["stillage"]["panels"] for b in frames]
    tares = [b["stillage"]["tare_kg"] for b in frames]
    gross = [float(b["gross_weight_kg"]) for b in frames]
    sizes = [b["outer_size_mm"] for b in frames]
    limit, wanted, most = opts["max_gross_kg"], opts["panels_per_stillage"], opts["max_panels"]
    unit = opts["holder"]
    alone = sum(1 for s in sizes if s["width"] > FRAME_WIDTH_MM)
    panels = sum(counts)
    parts = [f"{_n(panels, 'panel')} in {_n(len(frames), 'upright ' + unit)}, {_range(min(counts), max(counts))} "
             f"panel{'' if max(counts) == 1 else 's'} in each."]
    parts.append(f"A loaded {unit} is up to {max(s['length'] for s in sizes) / 1000:.2f} m long, "
                 f"{max(s['width'] for s in sizes) / 1000:.2f} m wide and {max(s['height'] for s in sizes) / 1000:.2f} m high, and "
                 f"weighs up to {max(gross):,.0f} kg with {'its empty frame' if unit == 'stillage' else 'the empty crate'} of {_range(min(tares), max(tares))} kg.")
    parts.append((f"Two {unit}s stand side by side in the container" if not alone else
                  f"A {unit} this wide leaves no room for a second one beside it" if alone == len(frames) else
                  f"Two {unit}s stand side by side in the container, except {alone} that need the whole width")
                 + ", and nothing stands on top of them.")
    limits_hit: List[str] = []
    if most:
        parts.append((f"You asked for {_n(wanted, 'panel')} in each, but the tender allows at most {most}, " + ("and the plan keeps to that." if max(counts) == most else
                      f"so the plan uses the program's own {unit} with at most {max(counts)}.")
                      if wanted and wanted > most else f"The tender allows at most {_n(most, 'panel')} in each, and the plan keeps to that."))
    if wanted and most and wanted > most:
        limits_hit.append("count")
    elif wanted:
        kinds = {(c["outer_size_mm"]["length"], c["outer_size_mm"]["width"], round(c["weight_kg"] / c["quantity"], 3))
                 for b in frames for c in b["contents"]}
        against = [limits_against(wanted, long, thick, kg, limit, ctype) for long, thick, kg in kinds]
        limits_hit = [w for w in ("mass", "width") if any(w in found for found in against)]
        words = {"mass": f"the {limit:,.0f} kg limit for a loaded {unit}" + (" (assumed)" if opts["max_gross_assumed"] else ""),
                 "width": f"the width of the container door ({door_opening_mm(ctype)[0]:,} mm)"}
        if limits_hit and all(against):
            parts.append(f"You asked for {_n(wanted, 'panel')} in each. That is over "
                         + " and ".join(words[w] for w in limits_hit) + f", so the plan uses at most {max(counts)}.")
        elif limits_hit:
            parts.append(f"You asked for {_n(wanted, 'panel')} in each. For some of the panels that is over "
                         + " and ".join(words[w] for w in limits_hit) + f", so those {unit}s hold fewer.")
    heavy = [b for b in frames if b["stillage"]["over_limit"]]
    if heavy:
        marks = _names([c["source_material_id"] or c["name"] for b in heavy for c in b["contents"]])
        parts.append(f"{_n(len(heavy), 'panel')} ({marks}) with a {'frame' if unit == 'stillage' else 'crate'} weigh{'s' if len(heavy) == 1 else ''} more than "
                     f"{limit:,.0f} kg: each has a {unit} of its own, and a person must decide how it is packed and lifted.")
    shaped = list(dict.fromkeys(c["source_material_id"] or c["name"] for b in frames for c in b["contents"] if c.get("panel_by") == "shape"))
    if shaped:
        parts.append(f"Taken for flat panels by their shape alone: {_names(shaped)}.")
    if crates:
        pieces = sum(_pieces_in(b) for b in crates)
        named = list(dict.fromkeys(str(c.get("source_material_id") or c.get("material_id") or c.get("name") or "")
                                   for b in crates for c in b.get("contents") or b.get("content") or []))
        parts.append(f"{_n(pieces, 'piece')} of the list {'was' if pieces == 1 else 'were'} not taken for flat panels ({_names(named)}) and "
                     f"{'is' if pieces == 1 else 'are'} planned in {_n(len(crates), 'crate' if unit == 'stillage' else 'other crate')}.")
    door_w, door_h = door_opening_mm(ctype)
    assumed = f"The size and mass of the {'frames' if unit == 'stillage' else 'crates'} and the door opening of the container ({door_w:,} x {door_h:,} mm)"
    assumed += (f" are assumptions, and so is the limit of {limit:,.0f} kg for a loaded {unit}" if opts["max_gross_assumed"]
                else f" are assumptions; the limit of {limit:,.0f} kg for a loaded {unit} is the one given")
    parts.append(assumed + ": a person checks them with the packer before the count is used.")
    return {
        "kind": "stillage", "holder": unit,
        "panels_per_unit": max(counts), "panels_per_unit_min": min(counts),
        "panels": panels, "units": len(frames), "crates": len(crates),
        "tare_kg_each": max(tares), "tare_kg_each_min": min(tares), "tare_kg_total": round(sum(tares), 1),
        "max_gross_kg": limit, "max_gross_assumed": opts["max_gross_assumed"],
        "heaviest_unit_kg": round(max(gross), 1),
        "heaviest_crate_kg": round(max((float(b.get("gross_weight_kg") or 0) for b in crates), default=0.0), 1) or None,
        "largest_unit_mm": [max(s["length"] for s in sizes), max(s["width"] for s in sizes), max(s["height"] for s in sizes)],
        "door_opening_mm": list(door_opening_mm(ctype)),
        "panels_per_stillage_asked": wanted, "max_panels": most, "limits_hit": limits_hit,
        "units_over_limit": len(heavy), "source": opts["source"],
        "text": " ".join(parts),
    }


def crates_over_the_door(plan: Dict[str, Any], boxes: Sequence[Dict[str, Any]], container_type: str) -> int:
    """Marks every crate that the plan sets into a container whose door it does not pass (box["cannot_load"]), the way
    it stands there. A container is higher inside than its door: a crate of 2,600 mm stands in a 40HQ and never gets in.
    The stillages have kept clear of the door since they were built."""
    ctype = str(container_type).upper()
    if ctype not in DOOR_OPENING_MM:
        return 0
    by_id = {str(b.get("box_id")): b for b in boxes if not is_stillage(b)}
    marked = 0
    for place in plan.get("layout") or []:
        box, size = by_id.get(str(place.get("box_id"))), place.get("size") or {}
        if box is None or box.get("cannot_load") or not size:
            continue
        high, wide, long = float(size["dz"]), min(float(size["dx"]), float(size["dy"])), max(float(size["dx"]), float(size["dy"]))
        door_w, door_h = DOOR_OPENING_MM[ctype]
        if high <= door_h and wide <= door_w:
            continue
        rows = [(str(c.get("source_material_id") or c.get("material_id") or ""), high if high > door_h else wide)
                for c in box.get("contents") or box.get("content") or []]
        box["cannot_load"] = piece_refusal(
            "crate_over_door", rows, ctype, side="high" if high > door_h else "wide", door_mm=door_h if high > door_h else door_w,
            other_types=[t for t in sorted(DOOR_OPENING_MM) if high <= DOOR_OPENING_MM[t][1] and wide <= DOOR_OPENING_MM[t][0] and long <= _inner(t)[0]])
        marked += 1
    return marked


#: Both walls of a crate, or its base and lid.
_CRATE_WALLS_MM = 80.0


def crates_too_tight(boxes: Sequence[Dict[str, Any]]) -> List[str]:
    """Crates that a piece of theirs does not go into, whichever way it lies: made lower to pass the door, a crate can end
    up smaller than its goods."""
    out = []
    for box in boxes:
        if is_stillage(box) or str(box.get("base_box_type")) == "crate_passthrough":
            continue
        inside = sorted(float(v or 0) - _CRATE_WALLS_MM for v in (box.get("outer_size_mm") or {}).values())
        for c in box.get("contents") or box.get("content") or []:
            piece = sorted(float(v or 0) for v in (c.get("outer_size_mm") or {}).values())
            if len(piece) == len(inside) == 3 and any(p > room + 1.0 for p, room in zip(piece, inside)):
                out.append(str(box.get("box_id")))
                break
    return out


def _roomy(boxes: Sequence[Dict[str, Any]], plan: Optional[Dict[str, Any]], container_type: str) -> int:
    """The number of containers that the pieces would need by their own mass and volume (half of the room used), when the
    plan takes at least twice as many; else 0. The program's crates for long and light goods are simple."""
    used = int((plan or {}).get("containers_used") or 0)
    if used < 2 or (plan or {}).get("can_fit") is not True:
        return 0
    mass = sum(float(b.get("gross_weight_kg") or 0) for b in boxes)
    pieces = [(c.get("outer_size_mm") or {}, float(c.get("quantity") or 1)) for b in boxes for c in b.get("contents") or b.get("content") or []]
    volume = sum(n * float(size.get("length") or 0) * float(size.get("width") or 0) * float(size.get("height") or 0) for size, n in pieces)
    if not volume:
        return 0
    enough = max(math.ceil(mass / _payload_kg(container_type)), math.ceil(volume / (0.5 * math.prod(_inner(container_type)))), 1)
    return enough if used >= 2 * enough else 0


def _crate_model(boxes: List[Dict[str, Any]], plan: Optional[Dict[str, Any]], container_type: str = "40HQ") -> Dict[str, Any]:
    from packing_assistant.tools.packing import HEAVY_PIECE_TAG

    counts = [_pieces_in(b) for b in boxes] or [0]
    tares = [max(float(b.get("gross_weight_kg") or 0) - float(b.get("net_weight_kg") or 0), 0.0) for b in boxes] or [0.0]
    parts = [f"{_n(sum(counts), 'piece')} in {_n(len(boxes), 'crate')} of the program's own crate model, "
             f"{_range(min(counts), max(counts))} piece{'' if max(counts) == 1 else 's'} in each."]
    fullest = max((int(p.get("boxes") or 0) for p in (plan or {}).get("per_container") or []), default=0)
    if fullest:
        parts.append(f"The fullest container holds {_n(fullest, 'crate')}.")
    flat = [c for b in boxes for c in b.get("contents") or b.get("content") or []
            if is_flat_panel({"外尺寸_mm": {"长": (c.get("outer_size_mm") or {}).get("length"),
                                         "宽": (c.get("outer_size_mm") or {}).get("width"),
                                         "高": (c.get("outer_size_mm") or {}).get("height")}})]
    enough = _roomy(boxes, plan, container_type)
    if flat and max(counts) <= 2:
        parts.append("Upright stillages usually take more panels, so the real number of containers can be much lower.")
    elif enough:
        parts.append(f"By their mass and volume the pieces would go into about {_n(enough, 'container')}: these crates are simple, and a packer may "
                     "need much fewer containers.")
    heavy = [b for b in boxes if HEAVY_PIECE_TAG in (b.get("special_attributes") or [])]
    if heavy:
        marks = _names([str(c.get("source_material_id") or c.get("name") or "") for b in heavy for c in b.get("contents") or []])
        parts.append(f"{_n(len(heavy), 'piece')} ({marks}) {'is' if len(heavy) == 1 else 'are'} heavier than the program's crate for "
                     f"that length takes: each has a crate of its own, and a person must size that crate or frame.")
    return {
        "kind": "crate",
        "panels_per_unit": max(counts), "panels_per_unit_min": min(counts), "panels": sum(counts), "units": len(boxes),
        "tare_kg_each": round(max(tares), 1), "tare_kg_each_min": round(min(tares), 1), "tare_kg_total": round(sum(tares), 1),
        "max_gross_kg": None, "max_gross_assumed": False,
        "heaviest_unit_kg": round(max((float(b.get("gross_weight_kg") or 0) for b in boxes), default=0.0), 1),
        "units_needing_design": len(heavy),
        "flat_panels": bool(flat and max(counts) <= 2), "enough_by_volume": enough or None,
        "text": " ".join(parts),
    }
