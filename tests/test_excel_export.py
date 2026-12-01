from datetime import UTC, date, datetime
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes.saved_view_query import column_kinds


def test_excel_export_returns_multisheet_xlsx_with_safe_string_cells():
    client = TestClient(app)
    response = client.post("/api/v1/export/xlsx", json={
        "sheets": [
            {
                "name": "订单/趋势",
                "columns": ["order_id", "created_at", "amount", "note"],
                "column_labels": {
                    "order_id": "订单编号",
                    "created_at": "订单创建时间",
                    "amount": "订单金额",
                    "note": "备注",
                },
                "rows": [{
                    "order_id": 7,
                    "created_at": "2026-09-10T13:45:00",
                    "amount": 25.5,
                    "note": "=1+1",
                }],
            },
            {"name": "订单/趋势", "columns": ["count"], "rows": [{"count": 1}]},
        ],
    })

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    with ZipFile(BytesIO(response.content)) as workbook:
        assert "xl/worksheets/sheet1.xml" in workbook.namelist()
        assert "xl/worksheets/sheet2.xml" in workbook.namelist()
        root = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        values = [node.text for node in root.findall(".//x:c/x:v", namespace)]
        assert values == ["7", "25.5"]
        text_values = [node.text for node in root.findall(".//x:c/x:is/x:t", namespace)]
        assert text_values[:4] == ["订单编号", "订单创建时间", "订单金额", "备注"]
        assert "2026-09-10T13:45:00" in text_values
        assert "=1+1" in text_values
        book_root = ET.fromstring(workbook.read("xl/workbook.xml"))
        sheet_names = [item.attrib["name"] for item in book_root.findall(".//x:sheet", namespace)]
        assert len(sheet_names) == 2
        assert sheet_names[0] != sheet_names[1]


def test_column_kind_detection_recognizes_timestamp_values_and_empty_timestamp_columns():
    assert column_kinds(
        ["created_at", "updated_at"],
        [{"created_at": datetime(2026, 9, 1, tzinfo=UTC), "updated_at": date(2026, 9, 2)}],
    ) == {"created_at": "date", "updated_at": "date"}
    assert column_kinds(["updated_at"], []) == {"updated_at": "date"}
