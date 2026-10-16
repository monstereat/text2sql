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
    """把多个工作表打包成 .xlsx 文件字节流，供接口直接作为下载内容返回。

    sheets 中每项需包含 name（表名）、columns（列名列表）、rows（行字典列表），
    以及可选的 column_labels（列名 -> 中文表头映射）。
    """
    output = BytesIO()
    # Excel 要求工作表名合法且不重复，先统一清洗并去重。
    safe_names = _unique_sheet_names([sheet["name"] for sheet in sheets])
    # .xlsx 本质是一个 ZIP 压缩包，内部由一组固定格式的 XML 部件组成；
    # 这里用标准库 zipfile 按规范逐个写入，不引入 openpyxl 等第三方依赖。
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as workbook:
        workbook.writestr("[Content_Types].xml", _content_types(len(sheets)))
        workbook.writestr("_rels/.rels", _root_relationships())
        workbook.writestr("xl/workbook.xml", _workbook_xml(safe_names))
        workbook.writestr("xl/_rels/workbook.xml.rels", _workbook_relationships(len(sheets)))
        # 每个分析项生成一个独立的工作表部件（sheet1.xml、sheet2.xml……）。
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
    """清洗工作表名：去掉 Excel 非法字符、截断到 31 字符，并保证互不重复。"""
    result = []
    used = set()
    for name in names:
        # 去掉 Excel 不允许的字符并截断到 31 字符；清空后回退为默认表名。
        base = re.sub(r"[\\/*?:\[\]]", "_", name).strip(" '")[:31] or "查询结果"
        candidate = base
        suffix = 2
        # 与已有表名冲突时追加 (2)、(3) 序号，保证不区分大小写的唯一性。
        while candidate.casefold() in used:
            marker = f" ({suffix})"
            candidate = f"{base[:31 - len(marker)]}{marker}"
            suffix += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return result


def _column_name(number: int) -> str:
    """把 1 起始的列号转成 Excel 列字母：1 -> A、26 -> Z、27 -> AA。"""
    name = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _worksheet_xml(columns: list[str], rows: list[dict], column_labels: dict[str, str]) -> bytes:
    """生成单个工作表的 XML：第一行是表头，其后按顺序写入各数据行。"""
    root = ET.Element(f"{{{MAIN_NS}}}worksheet")
    sheet_data = ET.SubElement(root, f"{{{MAIN_NS}}}sheetData")
    # 表头优先使用语义目录的中文标签，缺省时回退为真实列名。
    header = ET.SubElement(sheet_data, f"{{{MAIN_NS}}}row", {"r": "1"})
    for index, column in enumerate(columns, start=1):
        _write_cell(header, f"{_column_name(index)}1", column_labels.get(column, column))
    # 数据从第 2 行开始，行号与 Excel 中看到的行号保持一致。
    for row_number, row in enumerate(rows, start=2):
        xml_row = ET.SubElement(sheet_data, f"{{{MAIN_NS}}}row", {"r": str(row_number)})
        for index, column in enumerate(columns, start=1):
            _write_cell(xml_row, f"{_column_name(index)}{row_number}", row.get(column))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_cell(row, reference: str, value) -> None:
    """写入一个单元格，按值类型选择 Excel 的存储方式（数字、布尔或内联字符串）。"""
    cell = ET.SubElement(row, f"{{{MAIN_NS}}}c", {"r": reference})
    # 空值直接留空单元格即可，无需额外标记。
    if value is None:
        return
    # 布尔值使用 Excel 原生布尔单元格（t="b"，1 为真、0 为假）。
    if isinstance(value, bool):
        cell.set("t", "b")
        ET.SubElement(cell, f"{{{MAIN_NS}}}v").text = "1" if value else "0"
        return
    # 数字类型写入 <v> 数值标签，Excel 会按数字解析（可参与计算）。
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            text = str(value)
        else:
            text = str(value)
        ET.SubElement(cell, f"{{{MAIN_NS}}}v").text = text
        return
    # 日期/时间统一转成 ISO 文本存储；Excel 原生日期格式需要额外样式定义。
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    # 其余值全部用内联字符串（inlineStr）存储，省去共享字符串表。
    cell.set("t", "inlineStr")
    text = ET.SubElement(ET.SubElement(cell, f"{{{MAIN_NS}}}is"), f"{{{MAIN_NS}}}t")
    text.text = str(value)
    # 值前后带空白时设置 xml:space="preserve"，避免空白被读取端丢弃。
    if text.text != text.text.strip():
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _content_types(sheet_count: int) -> bytes:
    """生成 [Content_Types].xml：声明包内主工作簿和每个工作表部件的内容类型。"""
    root = ET.Element(f"{{{CONTENT_NS}}}Types")
    ET.SubElement(root, f"{{{CONTENT_NS}}}Default", {"Extension": "rels", "ContentType": "application/vnd.openxmlformats-package.relationships+xml"})
    ET.SubElement(root, f"{{{CONTENT_NS}}}Default", {"Extension": "xml", "ContentType": "application/xml"})
    ET.SubElement(root, f"{{{CONTENT_NS}}}Override", {"PartName": "/xl/workbook.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"})
    for index in range(1, sheet_count + 1):
        ET.SubElement(root, f"{{{CONTENT_NS}}}Override", {"PartName": f"/xl/worksheets/sheet{index}.xml", "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _root_relationships() -> bytes:
    """生成包级关系文件 _rels/.rels，指向整个文档的主部件 xl/workbook.xml。"""
    root = ET.Element(f"{{{PKG_REL_NS}}}Relationships")
    ET.SubElement(root, f"{{{PKG_REL_NS}}}Relationship", {
        "Id": "rId1",
        "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
        "Target": "xl/workbook.xml",
    })
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _workbook_xml(sheet_names: list[str]) -> bytes:
    """生成 xl/workbook.xml：按顺序登记所有工作表的名称和关系 ID。"""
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
    """生成 xl/_rels/workbook.xml.rels，把每个工作表条目映射到 sheetN.xml。"""
    root = ET.Element(f"{{{PKG_REL_NS}}}Relationships")
    for index in range(1, sheet_count + 1):
        ET.SubElement(root, f"{{{PKG_REL_NS}}}Relationship", {
            "Id": f"rId{index}",
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet",
            "Target": f"worksheets/sheet{index}.xml",
        })
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
