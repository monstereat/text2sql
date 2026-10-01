from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./data/demo.db"
    query_history_url: str = "sqlite:///./data/query_history.db"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    query_timeout_seconds: int = Field(default=10, ge=1, le=120)
    query_max_rows: int = Field(default=200, ge=1, le=1000)
    query_registry_path: str = "query_registry.yaml"
    semantic_catalog_path: str = "semantic_catalog.yaml"


@lru_cache
def get_settings() -> Settings:
    return Settings()
