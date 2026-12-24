# -*- coding: utf-8 -*-
"""Writes the Chinese practice files of the trial pack (trial/samples): a tender extract and two panel lists.

Everything in them is made up: the project, the parties, the panels and the weights. The lists look the way a factory
writes them (a title line, 宽 / 高 / 厚, a 合计 row), so they also show which headers are read.
Run: python trial/make_samples.py"""
from __future__ import annotations

import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = Path(__file__).resolve().parent / "samples"
TENDER, LIST_A, LIST_B = "中文-招标文件节选.docx", "中文-构件清单A.xlsx", "中文-构件清单B.xlsx"

CLAUSES = (
    ("虚构大厦幕墙工程招标文件（节选）", 0),
    ("本文件为练习用，全部内容都是虚构的，不是真实项目，也不来自任何单位。", None),
    ("第三章 工期与资料", 1),
    ("3.1 幕墙工程工期为 300 个日历天，自进场之日起计算。", None),
    ("3.2 投标人应随投标文件提交装柜和运输方案。", None),
    ("第四章 包装、运输和交货", 1),
    ("4.1 包装要求", 2),
    ("4.1.1 单元板块应采用钢制 A 字架竖直放置，玻璃面应贴膜保护，板块之间垫橡胶条，不得叠放。", None),
    ("4.1.2 每个 A 字架装板后的总重不得超过 2.5 吨，以满足工地塔吊的吊装能力。", None),
    ("4.2 集装箱", 2),
    ("4.2.1 板块应采用 40 尺高柜（40HQ）运输。", None),
    ("4.2.2 每个集装箱装载后的总重（含箱体自重）不得超过 22 吨。", None),
    ("4.3 绑扎：货物应按 CTU 规则在柜内绑扎牢固，并提交绑扎方案。", None),
    ("4.4 交货顺序：板块应按楼层由低到高分批到货，不得提前或混层到货。", None),
    ("4.5 进场时间：运输车辆仅可于每日 22:00 至次日 06:00 进入工地，每批到货应提前 48 小时书面通知总包单位。", None),
    ("4.6 工地没有堆放场地，板块到场后应当天吊装。", None),
)
HEAD = ("板块编号", "名称", "宽(mm)", "高(mm)", "厚(mm)", "单重(kg)", "数量", "楼层")
#: type -> (width, height, thickness mm, kg, pieces per floor)
TYPES = {"A": ("标准单元板块", 1500, 3600, 180, 270, 6), "B": ("窄单元板块", 1200, 3600, 180, 216, 4), "C": ("转角旁单元板块", 900, 3600, 180, 162, 2)}


def rows(floors: tuple[int, ...], heavier: dict[int, int]) -> list[tuple]:
    out = []
    for floor in floors:
        for kind, (name, width, height, thick, kg, pieces) in TYPES.items():
            each = heavier.get(floor, kg) if kind == "A" else kg
            out.append((f"DY-{floor:02d}-{kind}", name, width, height, thick, each, pieces, f"{floor}F"))
    return out


def write_list(name: str, title: str, lines: list[tuple]) -> None:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "构件清单"
    sheet.append([title])
    sheet.append(HEAD)
    for line in lines:
        sheet.append(line)
    sheet.append(("合计", None, None, None, None, sum(r[5] * r[6] for r in lines), sum(r[6] for r in lines), None))
    for column, width in zip("ABCDEFGH", (14, 18, 10, 10, 10, 10, 8, 8)):
        sheet.column_dimensions[column].width = width
    book.save(OUT / name)
    print(name, sum(r[6] for r in lines), "pieces", sum(r[5] * r[6] for r in lines), "kg")


def main() -> int:
    from packing_assistant.bidbook.word_file import WordFile

    OUT.mkdir(exist_ok=True)
    doc = WordFile(CLAUSES[0][0])
    for text, level in CLAUSES[1:]:
        doc.heading(text, level) if level else doc.paragraph(text)
    (OUT / TENDER).write_bytes(doc.to_bytes())
    write_list(LIST_A, "虚构大厦幕墙工程 单元板块清单 A 版（练习用，数据是编的）", rows((5, 6, 7), {}))
    write_list(LIST_B, "虚构大厦幕墙工程 单元板块清单 B 版（练习用，数据是编的）", rows((5, 6, 7, 8, 9), {7: 310}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
