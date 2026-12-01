"""Architecture dependency-direction tests."""

from __future__ import annotations

import ast
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
HARNESS_ROOT = APP_ROOT / "harness"
DOMAIN_ROOT = APP_ROOT / "domain"


def _app_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names if alias.name.startswith("app."))
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("app.")
        ):
            imports.add(node.module)
    return imports


def _python_files(root: Path) -> list[Path]:
    return [
        path
        for path in root.rglob("*.py")
        if "__pycache__" not in path.parts
    ]


def test_harness_does_not_depend_on_business_or_infrastructure_layers() -> None:
    forbidden_prefixes = (
        "app.domain",
        "app.infrastructure",
        "app.workflows",
        "app.tools",
        "app.evaluation",
    )
    violations: list[str] = []
    for path in _python_files(HARNESS_ROOT):
        for module in _app_imports(path):
            if module.startswith(forbidden_prefixes):
                violations.append(f"{path.relative_to(APP_ROOT)} -> {module}")
    assert violations == []


def test_harness_has_no_domain_specific_flat_modules() -> None:
    forbidden_files = ("tools.py", "retrieval.py", "prompts.py", "cache.py", "artifacts.py")
    assert [name for name in forbidden_files if (HARNESS_ROOT / name).exists()] == []


def test_domain_layer_does_not_depend_on_outer_layers() -> None:
    forbidden_prefixes = (
        "app.infrastructure",
        "app.workflows",
        "app.tools",
        "app.evaluation",
    )
    violations: list[str] = []
    for path in _python_files(DOMAIN_ROOT):
        for module in _app_imports(path):
            if module.startswith(forbidden_prefixes):
                violations.append(f"{path.relative_to(APP_ROOT)} -> {module}")
    assert violations == []


def test_entrypoint_and_domain_modules_use_canonical_paths() -> None:
    from app.api.main import app
    from app.domain import schemas
    from app.infrastructure import database, history
    from app.workflows import text2sql

    assert app.title == "Text2SQL API"
    assert schemas.BusinessQuerySpec.__module__ == "app.domain.schemas"
    assert database.get_schema.__module__ == "app.infrastructure.database"
    assert history.get_history.__module__ == "app.infrastructure.history"
    assert text2sql.generate_plan.__module__ == "app.workflows.text2sql.planner"


def test_moved_modules_resolve_project_root_resources_correctly() -> None:
    from app.api.routes.metadata import FRONTEND_PATH
    from app.domain.semantic_layer import _DEFAULT_CATALOG_PATH
    from app.infrastructure.saved_views import VIEWS_PATH

    project_root = APP_ROOT.parent
    for path in (FRONTEND_PATH, _DEFAULT_CATALOG_PATH, VIEWS_PATH):
        assert path.is_relative_to(project_root)
        assert path.exists()


def test_migrated_modules_have_no_flat_compatibility_shims() -> None:
    flat_modules = (
        "main.py", "database.py", "conversations.py", "history.py",
        "query_executor.py", "query_registry.py", "result_analysis.py",
        "saved_views.py", "schemas.py", "semantic_layer.py",
        "semantic_validation.py", "sql_guard.py", "text2sql.py",
        "insights.py", "excel_export.py", "page_dsl.py", "schema_refresh.py",
        "evaluation.py",
    )
    assert [name for name in flat_modules if (APP_ROOT / name).exists()] == []
