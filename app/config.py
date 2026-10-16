"""集中读取应用配置：数据库地址、LLM 凭据、超时与行数上限等，全部来自环境变量。"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


# BaseSettings 会自动从环境变量和 .env 文件读取与字段同名的配置（大小写不敏感），
# 并按声明的类型与默认值校验；密钥只走环境变量，不写进代码、不提交仓库。
class Settings(BaseSettings):
    """应用配置项；字段名对应环境变量名，如 database_url 对应 DATABASE_URL。"""
    # extra="ignore"：.env 中多出的无关变量不会导致启动失败。
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./data/demo.db"
    query_history_url: str = "sqlite:///./data/query_history.db"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    # 超时和行数上限带范围校验（ge/le），防止配成 0 或负数让防护失效。
    query_timeout_seconds: int = Field(default=10, ge=1, le=120)
    query_max_rows: int = Field(default=200, ge=1, le=1000)
    query_registry_path: str = "query_registry.yaml"
    semantic_catalog_path: str = "semantic_catalog.yaml"


@lru_cache
def get_settings() -> Settings:
    """进程内只解析一次配置并缓存，避免每个请求重复读取环境变量。"""
    return Settings()
