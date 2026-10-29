from app.domain.result_analysis import analyze_result, apply_chart_preference


def test_analyze_empty_result() -> None:
    summary, chart = analyze_result([], ["city", "revenue"])

    assert summary == "查询未返回数据。"
    assert chart is None


def test_analyze_single_row_summary() -> None:
    summary, chart = analyze_result(
        [{"paid_revenue": 125.5, "order_count": 3}],
        ["paid_revenue", "order_count"],
    )

    assert summary == "查询返回 1 行结果。paid_revenue：125.5；order_count：3"
    assert chart is None


def test_analyze_categorical_rows_suggests_bar_chart() -> None:
    summary, chart = analyze_result(
        [
            {"city": "上海", "paid_revenue": 120.0},
            {"city": "北京", "paid_revenue": 95.0},
        ],
        ["city", "paid_revenue"],
    )

    assert "2 行结果" in summary
    assert "柱状图" in summary
    assert chart == {
        "type": "bar",
        "title": "按city查看查询结果",
        "x_field": "city",
        "series": [{"name": "paid_revenue", "field": "paid_revenue"}],
    }


def test_analyze_date_rows_suggests_line_chart() -> None:
    summary, chart = analyze_result(
        [
            {"order_date": "2026-09-01", "paid_revenue": 120.0},
            {"order_date": "2026-09-02", "paid_revenue": 135.0},
        ],
        ["order_date", "paid_revenue"],
    )

    assert "折线图" in summary
    assert chart == {
        "type": "line",
        "title": "按order_date查看查询结果",
        "x_field": "order_date",
        "series": [{"name": "paid_revenue", "field": "paid_revenue"}],
    }


def test_analyze_multiple_rows_without_single_dimension_does_not_suggest_chart() -> None:
    summary, chart = analyze_result(
        [
            {"city": "上海", "status": "paid"},
            {"city": "北京", "status": "refunded"},
        ],
        ["city", "status"],
    )

    assert "2 行结果" in summary
    assert chart is None


def test_explicit_line_chart_overrides_categorical_default() -> None:
    summary, chart = analyze_result(
        [{"city": "上海", "revenue": 10}, {"city": "北京", "revenue": 12}],
        ["city", "revenue"],
    )

    summary, chart = apply_chart_preference("各城市收入用折线图对比", summary, chart)

    assert chart is not None and chart["type"] == "line"
    assert "按你的要求使用折线图" in summary


def test_explicit_pie_chart_overrides_date_default() -> None:
    summary, chart = analyze_result(
        [{"order_date": "2026-09-01", "revenue": 10}, {"order_date": "2026-09-02", "revenue": 12}],
        ["order_date", "revenue"],
    )

    _, chart = apply_chart_preference("按日期统计收入并用饼图展示", summary, chart)

    assert chart is not None and chart["type"] == "pie"


def test_table_only_request_suppresses_chart_and_chart_summary() -> None:
    summary, chart = analyze_result(
        [{"city": "上海", "revenue": 10}, {"city": "北京", "revenue": 12}],
        ["city", "revenue"],
    )

    summary, chart = apply_chart_preference("各城市收入，只看表格", summary, chart)

    assert chart is None
    assert "建议使用柱状图" not in summary


def test_chart_preference_keeps_missing_chart_missing() -> None:
    summary, chart = analyze_result([{"revenue": 10}], ["revenue"])

    summary, chart = apply_chart_preference("用折线图展示", summary, chart)

    assert chart is None
