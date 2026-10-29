# MySQL 运行与运维

项目运行时使用 MySQL，连接信息全部来自 `.env` 或部署环境变量。

## Schema 划分

| Schema | 内容 | 运行账号权限 |
|---|---|---|
| `text2sql` | `customers`、`orders` 等业务只读表 | `SELECT` |
| `text2sql_state` | `query_history`、`conversation_turns` 等应用状态表 | `SELECT`、`INSERT`、`UPDATE`、`DELETE`、`CREATE` |

业务查询引擎只执行只读事务；状态表由应用 ORM 自动创建和维护。

## 环境变量

```dotenv
DATABASE_URL=mysql+pymysql://text2sql:<app-password>@127.0.0.1:3306/text2sql?charset=utf8mb4
QUERY_HISTORY_URL=mysql+pymysql://text2sql:<app-password>@127.0.0.1:3306/text2sql_state?charset=utf8mb4
CONVERSATIONS_URL=mysql+pymysql://text2sql:<app-password>@127.0.0.1:3306/text2sql_state?charset=utf8mb4
```

运行时配置只接受 `mysql://` 或 `mysql+driver://` 连接串，防止误切回本地文件数据库。

## 本地 Docker MySQL

```bash
docker volume create text2sql_mysql_data
docker run -d --name text2sql-mysql \
  -e MYSQL_ROOT_PASSWORD='<root-password>' \
  -p 127.0.0.1:3306:3306 \
  -v text2sql_mysql_data:/var/lib/mysql \
  --restart unless-stopped \
  mysql:8.4 \
  --character-set-server=utf8mb4 \
  --collation-server=utf8mb4_unicode_ci
```

应用数据库和最小权限账号：

```sql
CREATE DATABASE IF NOT EXISTS text2sql
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS text2sql_state
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'text2sql'@'%' IDENTIFIED BY '<app-password>';
GRANT SELECT ON text2sql.* TO 'text2sql'@'%';
GRANT ALL PRIVILEGES ON text2sql_state.* TO 'text2sql'@'%';
FLUSH PRIVILEGES;
```

## 验证

```bash
.venv/bin/python - <<'PY'
from app.infrastructure.database import get_query_engine, refresh_schema
from app.infrastructure.history import get_history
from app.infrastructure.query_executor import execute_readonly

print(refresh_schema())
print(execute_readonly(get_query_engine(), "SELECT COUNT(*) AS n FROM orders", 10, 5))
print(len(get_history(5)))
PY
```

启动服务后检查：

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/api/v1/schema
curl 'http://127.0.0.1:8000/api/v1/history?limit=5'
```

## 运维要求

- 生产环境使用受管 MySQL、TLS、备份和独立迁移流水线。
- 业务库运行账号不要授予写权限。
- 状态库需要定期备份；删除旧会话前先确认保留策略。
- 容器数据位于 named volume `text2sql_mysql_data`，删除容器不会删除该卷。
