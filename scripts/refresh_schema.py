"""命令行入口：在数据库迁移成功后刷新 Text2SQL 实例中的 Schema 缓存。"""

from app.infrastructure.schema_refresh import main

if __name__ == "__main__":
    raise SystemExit(main())
