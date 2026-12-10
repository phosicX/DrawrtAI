r"""给"没有 MySQL 的开发机"造一份本地 SQLite 开发库（开发工具，不是运行路径）。

应用**永不建表**（ADR-0006 §1）：运行库是 MySQL，建表由运维以 root 执行 `db/schema.sql`。
本脚本只解决一件事——另外三台机器没有 MySQL 时，怎么把后端跑起来点页面：

    .\.venv\Scripts\python.exe scripts\init_dev_db.py
    .\.venv\Scripts\python.exe scripts\init_dev_db.py --path tmp/scratch.db --force

造完把打印出来的那一行写进**本机** `.env`（`.env` 已 gitignore，别提交）：

    DATABASE_URL=sqlite+pysqlite:///./tmp/dev.db

边界说清楚，免得下一个人误用：

- 这是**开发便利**，不是运行路径。真机验收、演示、合并前的真库冒烟一律在宿主机上用 MySQL。
- 库结构与测试库同源（`Base.metadata.create_all()`），所以本地看到的行为与测试一致；
  MySQL 专有行为（唯一键大小写不敏感、CHECK、级联）仍以宿主机为准。
- 默认拒绝覆盖已存在的文件；`--force` 才重建，防止手滑清掉本地数据。

退出码：0 = 建好；1 = 拒绝（文件已存在且没给 `--force`）、文件被占用、或建表失败。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import inspect  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.engine import build_engine  # noqa: E402
from app.db.models import Base  # noqa: E402

DEFAULT_PATH = Path("tmp") / "dev.db"


def _resolve_url(path: Path) -> str:
    """把文件路径变成 SQLite 文件库 URL（不用内存库：内存库跨线程不可用）。"""

    return f"sqlite+pysqlite:///{path.as_posix()}"


def _suggested_env_line(path: Path) -> str:
    """仓库内的默认路径给相对写法（换机器不用改）；其它路径给绝对写法。"""

    repo_relative = path.is_relative_to(REPO_ROOT)
    if repo_relative:
        relative = path.relative_to(REPO_ROOT).as_posix()
        return f"DATABASE_URL=sqlite+pysqlite:///./{relative}"
    return f"DATABASE_URL={_resolve_url(path)}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="造一份本地 SQLite 开发库，让没有 MySQL 的机器也能起服务点页面。"
    )
    parser.add_argument(
        "--path",
        default=str(DEFAULT_PATH),
        help=f"库文件路径（默认 {DEFAULT_PATH.as_posix()}，相对仓库根）",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="文件已存在时覆盖重建（默认拒绝，防止误删本地数据）",
    )
    args = parser.parse_args(argv)

    target = Path(args.path)
    if not target.is_absolute():
        target = (REPO_ROOT / target).resolve()
    if target.exists() and not args.force:
        print(f"refused: {target} 已存在；要重建请加 --force", file=sys.stderr)
        return 1
    if target.exists():
        # WAL 模式会留 -wal / -shm 两个伴随文件；一起删掉才算真的重建。
        # 后端还开着时 Windows 会锁住文件，unlink 抛 PermissionError——这恰是"重建 dev.db"
        # 最常发生的时刻，要给可读提示，不能让原始 traceback 漏出去。
        try:
            for path in (target, Path(f"{target}-wal"), Path(f"{target}-shm")):
                path.unlink(missing_ok=True)
        except OSError:
            print(
                f"failed: {target} 被其它进程占用（后端还开着？）；先停服务再 --force",
                file=sys.stderr,
            )
            return 1

    target.parent.mkdir(parents=True, exist_ok=True)
    settings = Settings(database_url=_resolve_url(target))
    engine = build_engine(settings)
    try:
        Base.metadata.create_all(engine)
        tables = sorted(inspect(engine).get_table_names())
    except Exception as exc:  # noqa: BLE001 - 开发脚本：把失败原因原样打出来就够
        print(f"failed: 建表出错（{type(exc).__name__}）：{exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    print(f"created {target}")
    print(f"tables  {', '.join(tables)}")
    print("把这一行写进本机 .env（别提交）:")
    print(f"  {_suggested_env_line(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
