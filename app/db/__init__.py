"""数据库访问层（v0.2，ADR-0006）：SQLAlchemy 模型、引擎与启动校验。

- `app.db.models`：四张表的唯一模型来源（`db/schema.sql` 的生成段由它生成）；
- `app.db.engine`：连接口径（UTC / 外键 / WAL）、启动校验与 `Database` 句柄。

路由与服务只通过 `request.app.state.runtime.db` 使用它；应用不建表。
"""