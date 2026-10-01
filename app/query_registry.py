import re
from functools import lru_cache
from pathlib import Path

import yaml

from app.config import get_settings


@lru_cache
def _load_registry() -> dict:
    path = Path(get_settings().query_registry_path)
    if not path.exists():
        return {"metrics": [], "templates": []}
    contents = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {
        "metrics": contents.get("metrics", []),
        "templates": contents.get("templates", []),
    }


def get_catalog() -> dict:
    registry = _load_registry()
    return {
        "metrics": registry["metrics"],
        "templates": [
            {key: template[key] for key in ("name", "description", "example")}
            for template in registry["templates"]
        ],
    }


def find_template(question: str) -> dict | None:
    normalized = re.sub(r"[\W_]+", "", question.casefold())
    for template in _load_registry()["templates"]:
        phrases = template.get("match_phrases", [])
        if any(re.sub(r"[\W_]+", "", phrase.casefold()) == normalized for phrase in phrases):
            return template
    return None
