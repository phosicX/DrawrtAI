"""v0.3 / v0.4 迁移脚本（#69 / #73 / #105）：结构覆盖、可重复执行、只改结构。

CI 只有 SQLite（ADR-0006 §1 的取舍），跑不了 MySQL 方言的 DDL；真机执行记录写在票据里。
所以这里是对 `db/migrations/*.sql` 这些**交付物**的静态契约断言，而不是行为测试：

- 逐字相等那条有先例：ADR-0006 §1 就是用「重新生成 == 文件里那一区」守住建库脚本漂移的；
- 迁移没有可执行的缝（应用永不执行它、CI 没有 MySQL），能守的只有"它到底写了什么"；
- 真机能不能跑通、可重复执行，靠票里贴的那次手工执行记录，不靠这里。

三条契约（对每个迁移文件）：

1. 新装脚本（`db/schema.sql` 的生成段）里的每个新表 / 新列，迁移里都有对应语句——
   否则"新装拿最新、已装跑 migration"会产出两种结构；
2. 每条改列 / 加约束都先查 `information_schema`，重复执行是空操作（AC：可重复跑得干净）；
3. 迁移只改结构：没有 `DROP TABLE` / `DROP COLUMN` / `DELETE FROM` / `TRUNCATE`。

迁移按文件名排序依次执行；后一个文件只追加（001 已合并，不改历史）。
"""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateColumn

from app.db.engine import REQUIRED_TABLES
from app.db.models import Base
from scripts import gen_schema

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "db" / "migrations"

#: v0.2 的四张表；迁移不需要再建它们。
V020_TABLES = frozenset({"app_user", "user_session", "image", "message"})

#: v0.2 两张被改的表的原始列（独立来源：v0.2.0 的 `db/schema.sql`）。
#: 迁移必须给每一张表补上"模型有、这里没有"的列。
V020_COLUMNS: dict[str, frozenset[str]] = {
    "image": frozenset(
        {
            "id",
            "owner_id",
            "task_id",
            "ordinal",
            "model",
            "model_name",
            "positive_prompt",
            "negative_prompt",
            "steps",
            "cfg",
            "sampler",
            "scheduler",
            "denoise",
            "seed",
            "width",
            "height",
            "mode",
            "favorited_at",
            "created_at",
        }
    ),
    "message": frozenset({"id", "user_id", "kind", "body", "created_at", "read_at"}),
}

_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")

#: v0.2 两张被改的表原有的约束；迁移必须补上"模型有、这里没有"的那些。
V020_CONSTRAINTS: dict[str, frozenset[str]] = {
    "image": frozenset({"ck_image_mode", "fk_image_owner"}),
    # ck_message_kind 在 v0.2 就存在，但枚举要换宽，单独由 CHECK 子句断言守。
    "message": frozenset({"ck_message_kind", "fk_message_user"}),
}


def _migration_paths() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def _migration_sql() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in _migration_paths())


def _first_migration_sql() -> str:
    return _migration_paths()[0].read_text(encoding="utf-8")


def _later_migration_sql() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in _migration_paths()[1:])


def _strip_literals(sql: str) -> str:
    """去掉所有单引号字符串与 `--` 注释，只留真正会执行的语句骨架。

    守卫里的 DDL 是**字符串**（`SET @sql = IF(..., 'ALTER TABLE ...', 'SELECT 1')`）；
    裸写在顶层的 `ALTER TABLE` 才是没守卫的那种——去掉字面量后还剩下 `ALTER` 就是它。
    """

    without_comments = re.sub(r"--[^\n]*", "", sql)
    return _STRING_LITERAL.sub("''", without_comments)


def _added_columns() -> dict[str, set[str]]:
    """模型里有、v0.2 没有的列；从模型算，不从迁移文本里抄。"""

    return {
        table: {column.name for column in Base.metadata.tables[table].columns} - baseline
        for table, baseline in V020_COLUMNS.items()
    }


def _later_column_patches() -> dict[str, set[str]]:
    """001 之后追加的列（`ALTER TABLE <表> ADD COLUMN <列>`），从迁移文本里读。"""

    patches: dict[str, set[str]] = {}
    later = _later_migration_sql().replace("''", "'")
    for table, column in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", later):
        patches.setdefault(table, set()).add(column)
    return patches


def _column_patches_after(owner: Path) -> dict[str, set[str]]:
    """只取 `owner` 之后追加的补列（005 建表后没有补列，因此结果为空）。"""

    patches: dict[str, set[str]] = {}
    later = "\n".join(
        path.read_text(encoding="utf-8")
        for path in _migration_paths()
        if path.name > owner.name
    ).replace("''", "'")
    for table, column in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", later):
        patches.setdefault(table, set()).add(column)
    return patches


def _owner_migration_for_table(table: str) -> Path:
    """每张新表恰好由一个迁移文件创建；005 的表不能拿去和 001 比。"""

    matches = [
        path
        for path in _migration_paths()
        if f"CREATE TABLE IF NOT EXISTS {table} (" in path.read_text(encoding="utf-8")
    ]
    assert len(matches) == 1, f"{table} 的 CREATE TABLE 应在且仅在一个迁移里：{matches}"
    return matches[0]


def test_migrations_are_ordered_and_have_the_planned_first_file() -> None:
    paths = _migration_paths()
    assert paths, "db/migrations/ 下没有任何迁移"
    # 计划里固定了 001 的文件名（docs/plans/v0.3-plan.md §2），别在实现时改名。
    assert paths[0].name == "001-v0.3-gallery.sql"
    assert [path.name for path in paths] == sorted(path.name for path in paths)


def test_migration_covers_every_new_table_and_column() -> None:
    """AC：已装 v0.2 的库能补齐所有新增表与 `image` / `message` 的新列。"""

    sql = _migration_sql()

    for table in sorted(set(REQUIRED_TABLES) - V020_TABLES):
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in sql, f"迁移没有建 {table}"

    added = _added_columns()
    for table, columns in added.items():
        assert columns, f"{table} 没有任何新增列？票面要求 image / message 各两列"
        for column in sorted(columns):
            assert re.search(rf"ADD COLUMN {column}\b", sql), f"迁移没有补 {table}.{column}"


def test_new_columns_match_the_model_ddl() -> None:
    """补列的 DDL 必须与模型编译结果逐字相同——迁移出来的库和新装的库不能有两套类型。"""

    # 守卫里的 SQL 是单引号字符串，里面的引号写了两遍；比较前先还原成真正的 SQL。
    migration = _migration_sql().replace("''", "'")

    for table, columns in _added_columns().items():
        for column in sorted(columns):
            ddl = str(
                CreateColumn(Base.metadata.tables[table].c[column]).compile(
                    dialect=mysql.dialect()
                )
            )
            assert f"ADD COLUMN {ddl}" in migration, f"{table}.{column} 的列定义与模型不一致"


def test_later_migrations_add_only_columns_that_exist_in_the_model() -> None:
    """后追加的迁移不能凭空造列；每条 ADD COLUMN 都要与模型 DDL 逐字相同。"""

    patches = _later_column_patches()
    assert patches, "001 之后没有任何补列？后追加的迁移必须与模型同步"
    later = _later_migration_sql().replace("''", "'")

    for table, columns in patches.items():
        model_table = Base.metadata.tables[table]
        for column in sorted(columns):
            assert column in model_table.c, f"迁移补了模型里没有的列 {table}.{column}"
            ddl = str(CreateColumn(model_table.c[column]).compile(dialect=mysql.dialect()))
            assert f"ADD COLUMN {ddl}" in later, f"{table}.{column} 的列定义与模型不一致"


def test_new_tables_match_the_fresh_install_script() -> None:
    """AC：新装脚本与迁移产出的每个新表逐字相同（否则升级库与新库会分叉）。"""

    generated = gen_schema.render_section()
    migration = _migration_sql()

    for table in sorted(set(REQUIRED_TABLES) - V020_TABLES):
        block = re.search(
            rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\) ENGINE=InnoDB;",
            generated,
            flags=re.DOTALL,
        )
        assert block is not None, f"生成段里没有 {table} 的 CREATE TABLE"

        # 新装段含后补的列；把它剥掉后，剩下的必须与该表自己的建表迁移一字不差。
        owner = _owner_migration_for_table(table)
        owner_sql = owner.read_text(encoding="utf-8")
        base = block.group(0)
        added = _column_patches_after(owner).get(table, set())
        for column in sorted(added):
            base = re.sub(rf"\n  {re.escape(column)} [^\n]*", "", base)
        assert base in owner_sql, f"{table} 的初始建表语句与 {owner.name} 不一致"
        if not added:
            assert block.group(0) in migration, f"{table} 的建表语句与 db/schema.sql 生成段不一致"


def test_changed_tables_gain_every_new_constraint() -> None:
    """不只列：索引 / CHECK / 外键也要进迁移，否则升级库少约束而 CI 仍绿。"""

    sql = _migration_sql().replace("''", "'")

    for table, baseline in V020_CONSTRAINTS.items():
        new_names = {
            constraint.name
            for constraint in Base.metadata.tables[table].constraints
            if constraint.name
        } - baseline
        assert new_names, f"{table} 没有任何新增约束？票面要求 image 有幂等索引与父子外键"
        for name in sorted(new_names):
            assert f"CONSTRAINT {name}" in sql, f"迁移没有给 {table} 加 {name}"

    # 两个枚举被改宽：CHECK 子句本身也要跟着换（只加列不改 CHECK 会让 work_review 插不进去）。
    assert "CHECK (kind IN ('normal', 'upscale'))" in sql
    assert "CHECK (kind IN ('frozen', 'unfrozen', 'work_review'))" in sql


def test_migration_is_rerunnable() -> None:
    """AC：可重复执行——每条 DDL 都先查 information_schema，已存在就走空操作。"""

    for path in _migration_paths():
        sql = path.read_text(encoding="utf-8")
        guards = sql.split("SET @sql = IF(")[1:]
        if "ALTER TABLE" in re.sub(r"--[^\n]*", "", sql):
            assert guards, f"{path.name} 里有 ALTER，却没有 information_schema 守卫"
        for guard in guards:
            assert "information_schema" in guard.split("PREPARE ", 1)[0], guard[:120]
        assert sql.count("PREPARE drawrtai_migration FROM @sql;") == len(guards)

        # 去掉字符串字面量后不该再剩下 DDL：剩下的那种是每次执行都会跑的直接语句。
        skeleton = _strip_literals(sql)
        for keyword in ("ALTER TABLE", "CREATE INDEX", "DROP CHECK"):
            assert keyword not in skeleton, f"{path.name}: {keyword} 没有 information_schema 守卫"
        # CREATE TABLE 允许直接写，但必须自带 IF NOT EXISTS（那本身就是幂等的）。
        assert re.search(r"CREATE TABLE (?!IF NOT EXISTS)", skeleton) is None


def test_migration_only_changes_structure() -> None:
    """迁移不写业务逻辑、不删数据（票面：迁移只改结构）。"""

    for path in _migration_paths():
        skeleton = _strip_literals(path.read_text(encoding="utf-8"))
        for keyword in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "TRUNCATE"):
            assert keyword not in skeleton, f"{path.name} 里出现了 {keyword}"
