"""Write a small, styled Excel report from the comparison displayed in the browser."""

import math
import re
from io import BytesIO
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZIP_DEFLATED, ZipFile


MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
# The input rows use CSV order. The workbook puts the scores and classifications up front.
_COLUMNS = (
    (0, "Combination", 18), (4, "DRS score", 13), (5, "Website classification", 26),
    (3, "Cell line", 16), (1, "Drug 1", 32), (2, "Drug 2", 32), (10, "Status", 20),
    (6, "Classification", 28), (7, "Model", 15), (8, "Feature family", 16),
    (9, "Release ID", 23), (11, "Error", 39),
)
_SCORE = 4
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_LITERAL_ESCAPE = re.compile(r"_(?=x[0-9a-fA-F]{4}_)")
_CLASS_STYLES = {"Synergistic Interaction": 6, "Additive Interaction": 7, "Antagonistic Interaction": 8}

_STYLES = f'''<styleSheet xmlns="{_MAIN}">
<numFmts count="1"><numFmt numFmtId="164" formatCode="0.0000"/></numFmts>
<fonts count="7">
  <font><sz val="11"/><color rgb="FF172820"/><name val="Calibri"/></font>
  <font><b/><sz val="17"/><color rgb="FF205540"/><name val="Calibri"/></font>
  <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
  <font><b/><sz val="11"/><color rgb="FF205540"/><name val="Calibri"/></font>
  <font><b/><sz val="11"/><color rgb="FF2E6045"/><name val="Calibri"/></font>
  <font><b/><sz val="11"/><color rgb="FF744508"/><name val="Calibri"/></font>
  <font><b/><sz val="11"/><color rgb="FF922828"/><name val="Calibri"/></font>
</fonts>
<fills count="7">
  <fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>
  <fill><patternFill patternType="solid"><fgColor rgb="FF173829"/><bgColor indexed="64"/></patternFill></fill>
  <fill><patternFill patternType="solid"><fgColor rgb="FFF1F5EB"/><bgColor indexed="64"/></patternFill></fill>
  <fill><patternFill patternType="solid"><fgColor rgb="FFE7F0DF"/><bgColor indexed="64"/></patternFill></fill>
  <fill><patternFill patternType="solid"><fgColor rgb="FFF8EEDB"/><bgColor indexed="64"/></patternFill></fill>
  <fill><patternFill patternType="solid"><fgColor rgb="FFF8E5E5"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="9">
  <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
  <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment vertical="center"/></xf>
  <xf numFmtId="0" fontId="2" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>
  <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
  <xf numFmtId="0" fontId="0" fillId="3" borderId="0" xfId="0" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
  <xf numFmtId="164" fontId="3" fillId="4" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="top" horizontal="right"/></xf>
  <xf numFmtId="0" fontId="4" fillId="4" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
  <xf numFmtId="0" fontId="5" fillId="5" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
  <xf numFmtId="0" fontId="6" fillId="6" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''


def _validate(rows):
    if not isinstance(rows, list) or not 2 <= len(rows) <= 3:
        raise ValueError("Export two or three comparison rows.")
    for row in rows:
        if not isinstance(row, list) or len(row) != len(_COLUMNS):
            raise ValueError("A comparison row is invalid.")
        try:
            for index, value in enumerate(row):
                if value is None:
                    continue
                if index == _SCORE:
                    if type(value) not in (int, float) or not math.isfinite(value):
                        raise ValueError
                elif not isinstance(value, str) or len(value) > 2048:
                    raise ValueError
        except (OverflowError, ValueError):
            raise ValueError("A comparison value is invalid.") from None


def _row(data, number, height):
    return SubElement(data, "row", r=str(number), ht=str(height), customHeight="1")


def _cell(row, index, value, style):
    address = chr(ord("A") + index) + row.attrib["r"]
    item = SubElement(row, "c", r=address, s=str(style))
    if isinstance(value, (int, float)):
        SubElement(item, "v").text = str(value)
    elif value:
        # Explicit inline text keeps names beginning with '=' from becoming formulas.
        item.set("t", "inlineStr")
        text = SubElement(SubElement(item, "is"), "t", {"xml:space": "preserve"})
        text.text = _LITERAL_ESCAPE.sub("_x005F_", _BAD_XML.sub("\ufffd", value)).replace("\r", "_x000D_")


def _sheet(rows):
    sheet = Element("worksheet", xmlns=_MAIN)
    SubElement(SubElement(sheet, "sheetPr"), "tabColor", rgb="FF205540")
    views = SubElement(sheet, "sheetViews")
    view = SubElement(views, "sheetView", workbookViewId="0", showGridLines="0")
    SubElement(view, "pane", ySplit="4", topLeftCell="A5", activePane="bottomLeft", state="frozen")
    SubElement(view, "selection", pane="bottomLeft", activeCell="A5", sqref="A5")
    columns = SubElement(sheet, "cols")
    for index, (_, _, width) in enumerate(_COLUMNS, start=1):
        SubElement(columns, "col", min=str(index), max=str(index), width=str(width), customWidth="1")
    data = SubElement(sheet, "sheetData")
    _cell(_row(data, 1, 32), 0, "Synergy-DRS | Comparison results", 1)
    cells = {row[3] for row in rows if row[3]}
    note = (f"Cell line {next(iter(cells))} · Research predictions" if len(cells) == 1 else
            "Use the same cell line for all pairs for a like-for-like comparison.")
    _cell(_row(data, 2, 22), 0, note, 3)
    headers = _row(data, 4, 28)
    for position, (_, heading, _) in enumerate(_COLUMNS):
        _cell(headers, position, heading, 2)
    for number, values in enumerate(rows, start=5):
        lines = max(sum(max(1, math.ceil(len(line) / width)) for line in str(values[index] or "").split("\n"))
                    for index, _, width in _COLUMNS)
        row = _row(data, number, min(96, max(25, lines * 16 + 4)))
        default_style = 3 if number % 2 else 4
        for position, (index, _, _) in enumerate(_COLUMNS):
            value = values[index]
            style = 5 if index == _SCORE else _CLASS_STYLES.get(value, default_style) if index == 5 else default_style
            _cell(row, position, value, style)
    SubElement(sheet, "autoFilter", ref=f"A4:L{4 + len(rows)}")
    return tostring(sheet, encoding="utf-8", xml_declaration=True)


def comparison_workbook(rows):
    """Return a file-like XLSX attachment with numeric scores and inert text cells."""
    _validate(rows)
    report = BytesIO()
    with ZipFile(report, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", f'''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="{MIME_TYPE}.main+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>''')
        archive.writestr("_rels/.rels", f'''<Relationships xmlns="{_PACKAGE_REL}">
<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>
</Relationships>''')
        archive.writestr("xl/_rels/workbook.xml.rels", f'''<Relationships xmlns="{_PACKAGE_REL}">
<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/>
</Relationships>''')
        archive.writestr("xl/workbook.xml", f'''<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">
<sheets><sheet name="Comparison" sheetId="1" r:id="rId1"/></sheets>
</workbook>''')
        archive.writestr("xl/styles.xml", _STYLES)
        archive.writestr("xl/worksheets/sheet1.xml", _sheet(rows))
    report.seek(0)
    return report
