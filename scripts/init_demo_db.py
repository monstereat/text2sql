from pathlib import Path

from sqlalchemy import create_engine

from app.config import get_settings
from app.demo_data import seed_demo_data


def main() -> None:
    url = get_settings().database_url
    if not url.startswith("sqlite:"):
        raise SystemExit("演示数据脚本只支持 SQLite，请使用 SQLite DATABASE_URL。")
    if url not in {"sqlite://", "sqlite:///:memory:"}:
        Path(url.removeprefix("sqlite:///").split("?", 1)[0]).parent.mkdir(
            parents=True, exist_ok=True
        )
    engine = create_engine(url)
    seed_demo_data(engine)
    print(f"演示数据库已初始化：{url}")


if __name__ == "__main__":
    main()
