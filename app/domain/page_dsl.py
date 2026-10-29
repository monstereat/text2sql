"""常用视图页面 DSL：限制组件、数据绑定和动作，避免把配置当成可执行代码。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.domain.schemas import SavedViewFilterDSL, SavedViewPageDSL

# 页面只能使用下方列出的组件、数据来源和交互动作。
_ALLOWED_BINDINGS = {
    "Header": {"title": "view.name", "question": "view.question"},
    "FilterPanel": {
        "filterFields": "filter_dsl.filters",
        "sourceFilterFields": "filter_dsl.source_filters",
        "sortFields": "filter_dsl.sort_fields",
        "search": "state.search",
        "filters": "state.filters",
        "sortBy": "state.sortBy",
        "sortDirection": "state.sortDirection",
    },
    "Table": {"columns": "result.columns", "rows": "result.rows"},
    "Pagination": {
        "page": "result.page",
        "pageSize": "result.page_size",
        "total": "result.total",
        "durationMs": "result.duration_ms",
    },
    "InsightsPanel": {"insights": "result.insights"},
}
_ALLOWED_STATIC_PROPS = {
    "Page": {"className"},
    "Header": set(),
    "FilterPanel": {"searchLabel", "applyLabel", "emptyHint"},
    "Table": set(),
    "Pagination": set(),
    "InsightsPanel": set(),
    "ExportButton": {"label"},
}
_ALLOWED_ACTION_PROPS = {
    "FilterPanel": {"onApply": "apply_filters"},
    "Pagination": {"onChange": "change_page"},
    "ExportButton": {"onClick": "export"},
}
_ALLOWED_CHILDREN = {
    "Page": {"Header", "FilterPanel", "Table", "Pagination", "InsightsPanel"},
    "Header": set(),
    "FilterPanel": {"ExportButton"},
    "Table": set(),
    "Pagination": set(),
    "InsightsPanel": set(),
    "ExportButton": set(),
}
_ACTION_DEFINITIONS = {
    "apply_filters": {
        "type": "run_saved_view",
        "resetPage": True,
        "includeInsights": "auto",
    },
    "change_page": {
        "type": "run_saved_view",
        "resetPage": False,
        "includeInsights": "never",
    },
    "export": {
        "type": "export_saved_view",
        "resetPage": False,
        "includeInsights": "never",
    },
}


def default_saved_view_page_dsl(
    filter_dsl: SavedViewFilterDSL | dict[str, Any] | None = None,
) -> SavedViewPageDSL:
    """根据已确认的筛选配置生成默认整页结构。"""
    validated_filter_dsl = _parse_filter_dsl(filter_dsl)

    def binding(path: str) -> dict[str, str]:
        return {"type": "Binding", "value": path}

    page = {
        "componentName": "Page",
        "props": {"className": "saved-view-page"},
        "children": [
            {
                "componentName": "Header",
                "props": {
                    "title": binding("view.name"),
                    "question": binding("view.question"),
                },
            },
            {
                "componentName": "FilterPanel",
                "props": {
                    "filterFields": binding("filter_dsl.filters"),
                    "sourceFilterFields": binding("filter_dsl.source_filters"),
                    "sortFields": binding("filter_dsl.sort_fields"),
                    "search": binding("state.search"),
                    "filters": binding("state.filters"),
                    "sortBy": binding("state.sortBy"),
                    "sortDirection": binding("state.sortDirection"),
                    "onApply": "apply_filters",
                    "searchLabel": "全文检索",
                    "applyLabel": "应用",
                    "emptyHint": "此标签未配置可筛选字段",
                },
                "children": [
                    {
                        "componentName": "ExportButton",
                        "props": {"onClick": "export", "label": "导出筛选结果 Excel"},
                    },
                ],
            },
            {
                "componentName": "Table",
                "props": {
                    "columns": binding("result.columns"),
                    "rows": binding("result.rows"),
                },
            },
            {
                "componentName": "Pagination",
                "props": {
                    "page": binding("result.page"),
                    "pageSize": binding("result.page_size"),
                    "total": binding("result.total"),
                    "durationMs": binding("result.duration_ms"),
                    "onChange": "change_page",
                },
            },
            {
                "componentName": "InsightsPanel",
                "props": {"insights": binding("result.insights")},
            },
        ],
    }
    raw_page_dsl = {
        "version": 2,
        "page": page,
        "dataSources": {
            "view": "saved_view",
            "result": "saved_view_result",
            "filterDsl": "saved_view_filter_dsl",
            "state": "saved_view_page_state",
        },
        "state": {
            "search": "",
            "filters": {},
            "sortBy": "",
            "sortDirection": "asc",
            "page": 1,
            "pageSize": 20,
        },
        "actions": _ACTION_DEFINITIONS,
        "filterDsl": validated_filter_dsl.model_dump(mode="json"),
    }
    return validate_saved_view_page_dsl(raw_page_dsl)


def validate_saved_view_page_dsl(
    value: SavedViewPageDSL | dict[str, Any],
    filter_dsl: SavedViewFilterDSL | None = None,
) -> SavedViewPageDSL:
    """渲染前检查组件树、属性、绑定路径和动作是否都在白名单内。"""
    try:
        page_dsl = (
            value if isinstance(value, SavedViewPageDSL)
            else SavedViewPageDSL.model_validate(value)
        )
    except ValidationError as exc:
        raise ValueError("页面 DSL 结构无效。") from exc

    if filter_dsl is not None:
        page_dsl = page_dsl.model_copy(update={"filter_dsl": filter_dsl})
    if page_dsl.state.sort_by and page_dsl.state.sort_by not in page_dsl.filter_dsl.sort_fields:
        raise ValueError("页面 DSL 的默认排序字段不在筛选 DSL 白名单内。")

    actual_actions = {
        name: action.model_dump(mode="json", by_alias=True)
        for name, action in page_dsl.actions.items()
    }
    if actual_actions != _ACTION_DEFINITIONS:
        raise ValueError("页面 DSL 包含未支持的动作或动作参数。")

    node_count = 0

    def visit(node, parent_name=None, depth=0):
        nonlocal node_count
        node_count += 1
        if node_count > 20 or depth > 3:
            raise ValueError("页面 DSL 的组件数量或嵌套层级超出限制。")
        component_name = node.component_name
        if parent_name is not None and component_name not in _ALLOWED_CHILDREN[parent_name]:
            raise ValueError(f"页面 DSL 不允许在 {parent_name} 下放置 {component_name}。")

        allowed_bindings = _ALLOWED_BINDINGS.get(component_name, {})
        allowed_actions = _ALLOWED_ACTION_PROPS.get(component_name, {})
        allowed_props = set(allowed_bindings) | set(allowed_actions) | _ALLOWED_STATIC_PROPS[component_name]
        if not set(node.props).issubset(allowed_props):
            raise ValueError(f"页面 DSL 的 {component_name} 包含不支持的属性。")

        for prop_name, expected_path in allowed_bindings.items():
            if prop_name not in node.props:
                continue
            binding = node.props[prop_name]
            if binding != {"type": "Binding", "value": expected_path}:
                raise ValueError(f"页面 DSL 的 {component_name}.{prop_name} 数据绑定无效。")

        for prop_name, expected_action in allowed_actions.items():
            if prop_name in node.props and node.props[prop_name] != expected_action:
                raise ValueError(f"页面 DSL 的 {component_name}.{prop_name} 动作无效。")

        for prop_name in _ALLOWED_STATIC_PROPS[component_name].intersection(node.props):
            if not isinstance(node.props[prop_name], str) or len(node.props[prop_name]) > 120:
                raise ValueError(f"页面 DSL 的 {component_name}.{prop_name} 必须是 120 字以内的文本。")

        for child in node.children:
            visit(child, component_name, depth + 1)

    if page_dsl.page.component_name != "Page":
        raise ValueError("页面 DSL 的根节点必须是 Page。")
    visit(page_dsl.page)
    return page_dsl


def page_dsl_for_saved_view(
    view: dict[str, Any],
    filter_dsl: SavedViewFilterDSL | None = None,
) -> SavedViewPageDSL:
    """读取新版页面；旧视图则用筛选 DSL 临时补出默认页面。"""
    if filter_dsl is None:
        raw_filter_dsl = view.get("page_dsl", {}).get("filterDsl") or view.get("filter_dsl")
        filter_dsl = _parse_filter_dsl(raw_filter_dsl)
    raw_page_dsl = view.get("page_dsl")
    if raw_page_dsl is None:
        return default_saved_view_page_dsl(filter_dsl)
    return validate_saved_view_page_dsl(raw_page_dsl, filter_dsl)


def _parse_filter_dsl(value: SavedViewFilterDSL | dict[str, Any] | None) -> SavedViewFilterDSL:
    if value is None:
        return SavedViewFilterDSL()
    try:
        return value if isinstance(value, SavedViewFilterDSL) else SavedViewFilterDSL.model_validate(value)
    except ValidationError as exc:
        raise ValueError("页面 DSL 中的筛选 DSL 无效。") from exc
