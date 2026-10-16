"""预设查询模板：把高频问题的标准 SQL 存入 YAML，命中时直接复用、不重新生成。"""

import re
from functools import lru_cache
from pathlib import Path

import yaml

from app.config import get_settings


@lru_cache
def _load_registry() -> dict:
    """加载 YAML 注册表并缓存；文件不存在时返回空目录而非报错。"""
    path = Path(get_settings().query_registry_path)
    if not path.exists():
        return {"templates": []}
    contents = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {"templates": contents.get("templates", [])}


def get_catalog() -> dict:
    """返回展示用目录；模板只保留 name/description/example 三个字段。"""
    registry = _load_registry()
    return {
        "templates": [
            {key: template[key] for key in ("name", "description", "example")}
            for template in registry["templates"]
        ],
    }


def find_template(question: str) -> dict | None:
    """去掉标点后，只有问题与预设短语完全相同时才复用预设 SQL。"""
    # \W 匹配所有非字母数字字符：去标点并统一小写，容忍输入的细微差异。
    normalized = re.sub(r"[\W_]+", "", question.casefold())
    for template in _load_registry()["templates"]:
        phrases = template.get("match_phrases", [])
        if any(re.sub(r"[\W_]+", "", phrase.casefold()) == normalized for phrase in phrases):
            return template
    return None
