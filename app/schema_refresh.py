"""迁移后通知 Text2SQL 实例重新读取数据库表结构。"""

import argparse
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def refresh_instance(base_url: str, timeout: float = 10) -> int:
    """刷新一个应用实例，并返回它发现的表数量。"""
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("地址必须是完整的 http:// 或 https:// URL。")
    if parsed_url.query or parsed_url.fragment:
        raise ValueError("应用地址不能带查询参数或片段。")

    endpoint = f"{base_url.rstrip('/')}/api/v1/schema/refresh"
    request = Request(endpoint, data=b"", headers={"Accept": "application/json"}, method="POST")
    with urlopen(request, timeout=timeout) as response:
        result = json.load(response)

    tables = result.get("tables") if isinstance(result, dict) else None
    if not isinstance(tables, list):
        raise TypeError("刷新接口没有返回 tables 列表。")
    return len(tables)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="数据库迁移成功后，刷新指定 Text2SQL 实例的 Schema 缓存。"
    )
    parser.add_argument(
        "--url",
        action="append",
        required=True,
        help="单进程应用实例地址；多实例时重复传入每个实例的直连地址。",
    )
    parser.add_argument("--timeout", type=float, default=10, help="单个实例请求超时秒数。")
    args = parser.parse_args(argv)

    failed = False
    for base_url in args.url:
        try:
            table_count = refresh_instance(base_url, timeout=args.timeout)
            print(f"[成功] {base_url}：已刷新，发现 {table_count} 张表。")
        except (HTTPError, URLError, OSError, ValueError, TypeError) as exc:
            failed = True
            # 不输出响应正文，避免把服务端返回的内部信息写入部署日志。
            print(f"[失败] {base_url}：{exc}", file=sys.stderr)

    return 1 if failed else 0
