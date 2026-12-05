"""集中读取应用配置：数据库地址、LLM 凭据、超时与行数上限等，全部来自环境变量。"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# BaseSettings 会自动从环境变量和 .env 文件读取与字段同名的配置（大小写不敏感），
# 并按声明的类型与默认值校验；密钥只走环境变量，不写进代码、不提交仓库。
class Settings(BaseSettings):
    """应用配置项；字段名对应环境变量名，如 database_url 对应 DATABASE_URL。"""
    # extra="ignore"：.env 中多出的无关变量不会导致启动失败。
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = (
        "mysql+pymysql://text2sql:change-me@127.0.0.1:3306/text2sql?charset=utf8mb4"
    )
    query_history_url: str = (
        "mysql+pymysql://text2sql:change-me@127.0.0.1:3306/text2sql_state?charset=utf8mb4"
    )
    conversations_url: str = (
        "mysql+pymysql://text2sql:change-me@127.0.0.1:3306/text2sql_state?charset=utf8mb4"
    )
    llm_provider: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    # Optional per-role routing. Empty values fall back to LLM_MODEL.
    llm_planner_model: str = ""
    llm_insight_model: str = ""
    llm_timeout_seconds: int = Field(default=30, ge=1, le=120)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_max_output_tokens: int = Field(default=2000, ge=64, le=32000)
    llm_max_concurrency: int = Field(default=4, ge=1, le=100)
    # Ask compatible providers for JSON output; disable for providers that do
    # not support OpenAI response_format.
    llm_json_mode: bool = True
    # Use LangChain structured output for the planner. Disable for providers
    # that do not support tool calling / JSON schema output.
    llm_structured_output: bool = True
    context_max_input_tokens: int = Field(default=12000, ge=1000, le=128000)
    context_reserved_output_tokens: int = Field(default=2000, ge=256, le=32000)
    trace_max_runs: int = Field(default=200, ge=10, le=5000)
    # Optional JSONL persistence for finished metadata-only traces.
    trace_log_path: str = ""
    wecom_bot_id: str = ""
    wecom_bot_secret: str = ""
    # Explicit opt-in prevents accidental live connections during local startup.
    wecom_aibot_autostart: bool = False
    # Comma-separated enterprise WeCom UserIDs; empty means deny all.
    wecom_allowed_user_ids: str = ""
    wecom_bot_ws_url: str = "wss://openws.work.weixin.qq.com"
    wecom_group_poll_enabled: bool = False
    wecom_group_poll_chat_ids: str = ""
    wecom_group_poll_interval_seconds: int = Field(default=10, ge=3, le=60)
    wecom_cli_command: str = "wecom-cli"
    wecom_cli_config_dir: str = ""
    schema_context_max_tables: int = Field(default=20, ge=1, le=200)
    # Tool outputs larger than this are optionally written to an artifact store.
    tool_output_max_chars: int = Field(default=8000, ge=1000, le=1000000)
    artifact_dir: str = ""
    # read_only: allow only READ_ONLY tools; auto: allow all registered tools;
    # deny_all: block every tool invocation.
    tool_policy_mode: Literal["read_only", "auto", "deny_all"] = "read_only"
    # Comma-separated tool names; empty means all registered tools are eligible.
    tool_allowlist: str = ""
    # 超时和行数上限带范围校验（ge/le），防止配成 0 或负数让防护失效。
    query_timeout_seconds: int = Field(default=10, ge=1, le=120)
    query_max_rows: int = Field(default=200, ge=1, le=1000)
    sql_max_repairs: int = Field(default=2, ge=0, le=5)
    session_cache_ttl_seconds: int = Field(default=30, ge=0, le=3600)
    session_cache_max_entries: int = Field(default=1024, ge=16, le=100000)
    query_registry_path: str = "query_registry.yaml"
    semantic_catalog_path: str = "semantic_catalog.yaml"

    @field_validator("database_url", "query_history_url", "conversations_url")
    @classmethod
    def require_mysql_runtime_urls(cls, value: str) -> str:
        """The application runtime is MySQL-only."""

        normalized = value.strip().casefold()
        if not normalized.startswith(("mysql://", "mysql+")):
            raise ValueError("运行时只支持 MySQL 连接串。")
        return value


@lru_cache
def get_settings() -> Settings:
    """进程内只解析一次配置并缓存，避免每个请求重复读取环境变量。"""
    return Settings()
