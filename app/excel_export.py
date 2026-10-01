"""Small dependency-free XLSX writer for already returned query rows."""

from __future__ import annotations

import math
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree as ET

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
ET.register_namespace("", MAIN_NS)
ET.register_namespace("r", REL_NS)


def create_workbook(sheets: list[dict]) -> bytes:
    output = BytesIO()
    safe_names = _unique_sheet_names([sheet["name"] for sheet in sheets])
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as workbook:
        workbook.writestr("[Content_Types].xml", _content_types(len(sheets)))
        workbook.writestr("_rels/.rels", _root_relationships())
        workbook.writestr("xl/workbook.xml", _workbook_xml(safe_names))
        workbook.writestr("xl/_rels/workbook.xml.rels", _workbook_relationships(len(sheets)))
        for index, sheet in enumerate(sheets, start=1):
            workbook.writestr(
                f"xl/worksheets/sheet{index}.xml",
                _worksheet_xml(
                    sheet["columns"],
                    sheet["rows"],
                    sheet.get("column_labels", {}),
                ),
            )
    return output.getvalue()


def _unique_sheet_names(names: list[str]) -> list[str]:
    result = []
    used = set()
    for name in names:
        base = re.sub(r"[\\/*?:\[\]]", "_", name).strip(" '")[:31] or "查询结果"
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            marker = f" ({suffix})"
            candidate = f"{base[:31 - len(marker)]}{marker}"
            suffix += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return result


def _column_name(number: int) -> str:
    name = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _worksheet_xml(columns: list[str], rows: list[dict], column_labels: dict[str, str]) -> bytes:
    root = ET.Element(f"{{{MAIN_NS}}}worksheet")
    sheet_data = ET.SubElement(root, f"{{{MAIN_NS}}}sheetData")
    header = ET.SubElement(sheet_data, f"{{{MAIN_NS}}}row", {"r": "1"})
    for index, column in enumerate(columns, start=1):
        _write_cell(header, f"{_column_name(index)}1", column_labels.get(column, column))
    for row_number, row in enumerate(rows, start=2):
        xml_row = ET.SubElement(sheet_data, f"{{{MAIN_NS}}}row", {"r": str(row_number)})
        for index, column in enumerate(columns, start=1):
            _write_cell(xml_row, f"{_column_name(index)}{row_number}", row.get(column))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_cell(row, reference: str, value) -> None:
    cell = ET.SubElement(row, f"{{{MAIN_NS}}}c", {"r": reference})
    if value is None:
        return
    if isinstance(value, bool):
        cell.set("t", "b")
        ET.SubElement(cell, f"{{{MAIN_NS}}}v").text = "1" if value else "0"
        return
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            text = str(value)
        else:
            text = str(value)
        ET.SubElement(cell, f"{{{MAIN_NS}}}v").text = text
        return
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    cell.set("t", "inlineStr")
    text = ET.SubElement(ET.SubElement(cell, f"{{{MAIN_NS}}}is"), f"{{{MAIN_NS}}}t")
    text.text = str(value)
    if text.text != text.text.strip():
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _content_types(sheet_count: int) -> bytes:
    root = ET.Element(f"{{{CONTENT_NS}}}Types")
    ET.SubElement(root, f"{{{CONTENT_NS}}}Default", {"Extension": "rels", "ContentType": "application/vnd.openxmlformats-package.relationships+xml"})
    ET.SubElement(root, f"{{{CONTENT_NS}}}Default", {"Extension": "xml", "ContentType": "application/xml"})
    ET.SubElement(root, f"{{{CONTENT_NS}}}Override", {"PartName": "/xl/workbook.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"})
    for index in range(1, sheet_count + 1):
        ET.SubElement(root, f"{{{CONTENT_NS}}}Override", {"PartName": f"/xl/worksheets/sheet{index}.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _root_relationships() -> bytes:
    root = ET.Element(f"{{{PKG_REL_NS}}}Relationships")
    ET.SubElement(root, f"{{{PKG_REL_NS}}}Relationship", {
        "Id": "rId1",
        "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
        "Target": "xl/workbook.xml",
    })
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _workbook_xml(sheet_names: list[str]) -> bytes:
    root = ET.Element(f"{{{MAIN_NS}}}workbook")
    sheets = ET.SubElement(root, f"{{{MAIN_NS}}}sheets")
    for index, name in enumerate(sheet_names, start=1):
        ET.SubElement(sheets, f"{{{MAIN_NS}}}sheet", {
            "name": name,
            "sheetId": str(index),
            f"{{{REL_NS}}}id": f"rId{index}",
        })
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _workbook_relationships(sheet_count: int) -> bytes:
    root = ET.Element(f"{{{PKG_REL_NS}}}Relationships")
    for index in range(1, sheet_count + 1):
        ET.SubElement(root, f"{{{PKG_REL_NS}}}Relationship", {
            "Id": f"rId{index}",
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet",
            "Target": f"worksheets/sheet{index}.xml",
        })
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
