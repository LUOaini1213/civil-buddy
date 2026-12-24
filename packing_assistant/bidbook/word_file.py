"""A small Word (.docx) writer on the standard library: headings, paragraphs, lists and real tables.

The trial pack carries no python-docx. A .docx is a zip of XML parts; this writes the five parts Word needs, with the
elements in the order the WordprocessingML schema asks for, so Word opens the file without a repair message."""
from __future__ import annotations

import io
import re
import zipfile
from typing import List, Optional, Sequence
from xml.sax.saxutils import escape

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
#: characters XML 1.0 does not allow; a tender can carry them (vertical tabs, form feeds)
_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_FONTS = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" w:cs="Calibri"/>'
#: A4 in twentieths of a point, with 2 cm margins: the text width of a portrait and of a landscape page
PORTRAIT, LANDSCAPE = (11906, 16838), (16838, 11906)
_MARGIN = 1134

_CONTENT_TYPES = (
    _HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '</Types>')
_RELS = (
    _HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
_DOC_RELS = (
    _HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')


def _style(ident: str, name: str, size: int, *, before: int, after: int, bold: bool = False, level: Optional[int] = None,
           default: bool = False) -> str:
    keep = '<w:keepNext/>' if level is not None else ""
    outline = f'<w:outlineLvl w:val="{level}"/>' if level is not None else ""
    return (f'<w:style w:type="paragraph"{" w:default=" + chr(34) + "1" + chr(34) if default else ""} w:styleId="{ident}"><w:name w:val="{name}"/>'
            + ("" if default else '<w:basedOn w:val="Normal"/>') + '<w:qFormat/>'
            f'<w:pPr>{keep}<w:spacing w:before="{before}" w:after="{after}"/>{outline}</w:pPr>'
            f'<w:rPr>{_FONTS}{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr></w:style>')


_STYLES = (
    _HEAD + f'<w:styles xmlns:w="{_W}"><w:docDefaults><w:rPrDefault><w:rPr>{_FONTS}<w:sz w:val="21"/><w:szCs w:val="21"/>'
    '<w:lang w:val="en-GB" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>'
    + _style("Normal", "Normal", 21, before=0, after=100, default=True)
    + _style("Title", "Title", 34, before=0, after=120, bold=True)
    + _style("Heading1", "heading 1", 27, before=280, after=100, bold=True, level=0)
    + _style("Heading2", "heading 2", 23, before=200, after=80, bold=True, level=1)
    + '</w:styles>')


def clean(text: object) -> str:
    return _BAD.sub(" ", str(text if text is not None else ""))


def _run(text: object, *, bold: bool = False, size: Optional[int] = None) -> str:
    props = ("<w:b/>" if bold else "") + (f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>' if size else "")
    lines = clean(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in lines)
    return f'<w:r>{"<w:rPr>" + props + "</w:rPr>" if props else ""}{body}</w:r>'


class WordFile:
    """Paragraphs and tables in reading order; ``landscape()`` starts a landscape section for a wide table."""

    def __init__(self, title: str) -> None:
        self._body: List[str] = []
        self._size = PORTRAIT
        self.paragraph(title, style="Title")

    @property
    def text_width(self) -> int:
        return self._size[0] - 2 * _MARGIN

    def paragraph(self, text: object, *, style: str = "", lead: str = "") -> None:
        """``lead``: a bold beginning ("S2 (Clause 4.8). ") in front of the text."""
        props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        self._body.append(f"<w:p>{props}{_run(lead, bold=True) if lead else ''}{_run(text)}</w:p>")

    def heading(self, text: object, level: int = 1) -> None:
        self.paragraph(text, style=f"Heading{level}")

    def bullet(self, text: object) -> None:
        # a hanging indent with a typed bullet: no numbering part to keep in step
        self._body.append('<w:p><w:pPr><w:spacing w:before="0" w:after="60"/><w:ind w:left="340" w:hanging="227"/></w:pPr>'
                          + _run("\u2022 " + clean(text)) + "</w:p>")

    def table(self, head: Sequence[object], rows: Sequence[Sequence[object]], widths: Sequence[float]) -> None:
        """``widths``: shares of the text width. The header row repeats on every page."""
        if len(widths) != len(head) or any(len(r) != len(head) for r in rows):
            raise ValueError("every row needs one cell per column")
        total = float(sum(widths))
        cols = [int(self.text_width * w / total) for w in widths]
        edges = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="9AA5B1"/>'
                        for side in ("top", "left", "bottom", "right", "insideH", "insideV"))

        def row(cells: Sequence[object], header: bool) -> str:
            out = "".join(
                f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>' + ('<w:shd w:val="clear" w:color="auto" w:fill="E8EDF3"/>' if header else "")
                + f'</w:tcPr><w:p><w:pPr><w:spacing w:before="40" w:after="40"/></w:pPr>{_run(c, bold=header, size=18)}</w:p></w:tc>'
                for w, c in zip(cols, cells))
            return f'<w:tr><w:trPr><w:cantSplit/>{"<w:tblHeader/>" if header else ""}</w:trPr>{out}</w:tr>'

        self._body.append(
            f'<w:tbl><w:tblPr><w:tblW w:w="{sum(cols)}" w:type="dxa"/><w:tblBorders>{edges}</w:tblBorders><w:tblLayout w:type="fixed"/>'
            '<w:tblCellMar><w:left w:w="85" w:type="dxa"/><w:right w:w="85" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f'<w:tblGrid>{"".join(f"<w:gridCol w:w={chr(34)}{w}{chr(34)}/>" for w in cols)}</w:tblGrid>'
            + row(head, True) + "".join(row(r, False) for r in rows) + "</w:tbl>")
        self._body.append('<w:p><w:pPr><w:spacing w:before="0" w:after="60"/></w:pPr></w:p>')      # Word wants a paragraph after a table

    def _section(self) -> str:
        w, h = self._size
        turn = ' w:orient="landscape"' if w > h else ""
        return (f'<w:sectPr><w:pgSz w:w="{w}" w:h="{h}"{turn}/><w:pgMar w:top="{_MARGIN}" w:right="{_MARGIN}" w:bottom="{_MARGIN}" '
                f'w:left="{_MARGIN}" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>')

    def landscape(self) -> None:
        self._body.append(f"<w:p><w:pPr>{self._section()}</w:pPr></w:p>")
        self._size = LANDSCAPE

    def to_bytes(self) -> bytes:
        document = (_HEAD + f'<w:document xmlns:w="{_W}"><w:body>' + "".join(self._body) + self._section() + "</w:body></w:document>")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, text in (("[Content_Types].xml", _CONTENT_TYPES), ("_rels/.rels", _RELS), ("word/document.xml", document),
                               ("word/_rels/document.xml.rels", _DOC_RELS), ("word/styles.xml", _STYLES)):
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))       # the same input gives the same bytes
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, text.encode("utf-8"))
        return buf.getvalue()
