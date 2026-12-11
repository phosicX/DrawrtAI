r"""清空开发库里的业务数据（图片 / 消息 / 会话），保留账号。

演示前想从干净状态开始时用。**不是运行路径**：应用本身从不删库，删表更是不可能的。

    .\.venv\Scripts\python.exe scripts\reset_dev_data.py            # 只统计，不删（dry-run）
    .\.venv\Scripts\python.exe scripts\reset_dev_data.py --yes      # 真删
    .\.venv\Scripts\python.exe scripts\reset_dev_data.py --yes --include-users

边界说清楚：

- 默认**保留 `app_user`**：删 `message` / `image` / `user_session` 三张表的数据，
  连同这些图片在 `var/images/<id>.png`、`var/cache/<id>.webp` 下的文件一起删。
- `--include-users` 才会连账号一起删（管理员也要重新 `create_admin.py`）。
- 只对本机库生效：`DATABASE_URL` 的 host 不是 `127.0.0.1` / `localhost` 时**拒绝执行**，
  除非显式给 `--force-remote`；此时**只删库里的行、不动本机 `var/` 下的文件**
  （id 来自远端库，本机同名文件与它无关，按 id 删会误伤）。
- 不给 `--yes` 一律不动，只打印"将要删多少"。
- 单个图片文件删不掉（被占用）不中断整轮清理，最后报成功 / 失败个数。

退出码：0 = 完成（含 dry-run）；1 = 拒绝或失败。
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import delete, func, select  # noqa: E402
from sqlalchemy.engine.url import make_url  # noqa: E402
from sqlalchemy.exc import ArgumentError  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.engine import Database, DatabaseStartupError  # noqa: E402
from app.db.models import AppUser, Image, Message, UserSession  # noqa: E402
from app.services.images import ImageStore  # noqa: E402

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", None}


class UrlError(ValueError):
    """`DATABASE_URL` 畸形：要给可读拒绝，不能让 sqlalchemy 的异常漏出去。"""


def _host_of(database_url: str | None) -> str | None:
    """取连接串里的 host；SQLite 没有 host，返回 None（算本机）。

    连接串畸形时抛 `UrlError`：调用方要把它转成可读的拒绝信息，不能让 `ArgumentError` 裸奔。
    """

    text = (database_url or "").strip()
    if not text:
        return None
    try:
        return make_url(text).host
    except ArgumentError as exc:
        raise UrlError("DATABASE_URL 不是合法的连接串") from exc


def _counts(db: Database) -> dict[str, int]:
    with db.engine.connect() as conn:
        return {
            "app_user": conn.execute(select(func.count()).select_from(AppUser)).scalar_one(),
            "user_session": conn.execute(
                select(func.count()).select_from(UserSession)
            ).scalar_one(),
            "image": conn.execute(select(func.count()).select_from(Image)).scalar_one(),
            "message": conn.execute(select(func.count()).select_from(Message)).scalar_one(),
        }


@dataclass
class ResetResult:
    """删了什么：每张表的行数，以及图片文件的成功 / 失败个数。"""

    rows: dict[str, int]
    files_removed: int = 0
    files_failed: int = 0


def reset(
    db: Database,
    settings: Settings,
    *,
    include_users: bool,
    delete_files: bool = True,
) -> ResetResult:
    """先删图片文件、再按外键顺序删行。

    `delete_files=False` 用于 `--force-remote`：那时 id 来自远端库，本机 `var/` 下同 id 的文件
    与它无关，按 id 删会误伤本地图片。
    """

    with db.engine.connect() as conn:
        image_ids = list(conn.execute(select(Image.id)).scalars())

    files_removed = 0
    files_failed = 0
    if delete_files:
        store = ImageStore(settings)
        for image_id in image_ids:
            try:
                store.remove(image_id)
            except OSError:
                # 单个文件被占用不该中断整轮清理：记下来，下一轮再补。
                files_failed += 1
            else:
                files_removed += 1

    rows: dict[str, int] = {}
    with db.engine.begin() as conn:
        rows["message"] = conn.execute(delete(Message)).rowcount
        rows["image"] = conn.execute(delete(Image)).rowcount
        rows["user_session"] = conn.execute(delete(UserSession)).rowcount
        if include_users:
            rows["app_user"] = conn.execute(delete(AppUser)).rowcount
    return ResetResult(rows=rows, files_removed=files_removed, files_failed=files_failed)


def main(argv: list[str] | None = None, *, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="清空开发库里的图片 / 消息 / 会话（默认保留账号，默认只统计不删）。"
    )
    parser.add_argument("--yes", action="store_true", help="真的删；不加只打印将要删多少")
    parser.add_argument(
        "--include-users",
        action="store_true",
        help="连 app_user 一起删（管理员也要重建）",
    )
    parser.add_argument(
        "--force-remote",
        action="store_true",
        help="DATABASE_URL 指向非本机时也执行（默认拒绝）",
    )
    args = parser.parse_args(argv)

    resolved = settings or Settings.from_env()
    try:
        host = _host_of(resolved.database_url)
    except UrlError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    forced_remote = host not in LOCAL_HOSTS
    if forced_remote and not args.force_remote:
        print(
            f"refused: DATABASE_URL 指向 {host}，不是本机；确认要删请加 --force-remote",
            file=sys.stderr,
        )
        return 1

    db = Database(resolved)
    try:
        db.start()
    except DatabaseStartupError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1

    try:
        counts = _counts(db)
        target = ", ".join(f"{table}={count}" for table, count in counts.items())
        if not args.yes:
            print(f"dry-run: {target}")
            if forced_remote:
                print("目标不是本机库：只删库里的行，不动本机 var/ 下的文件")
            if not args.include_users:
                print("加 --yes 才真删；app_user 默认保留，要一起删加 --include-users")
            else:
                print("加 --yes 才真删（--include-users：账号也会删）")
            return 0

        result = reset(
            db,
            resolved,
            include_users=args.include_users,
            delete_files=not forced_remote,
        )
        detail = ", ".join(f"{table}={count}" for table, count in result.rows.items())
        print(f"removed: {detail}")
        if forced_remote:
            print("files  : 跳过（远端库，本机 var/ 下的同名文件与它无关）", file=sys.stderr)
        elif result.files_failed:
            print(
                f"files  : 删了 {result.files_removed} 个，{result.files_failed} 个被占用没删掉"
                "（停掉占用它的进程后可再跑一次）",
                file=sys.stderr,
            )
        else:
            print(f"files  : 删了 {result.files_removed} 个")
        if not args.include_users:
            print(f"kept   : app_user={counts['app_user']}（要一起删加 --include-users）")
        return 0
    finally:
        db.stop()


if __name__ == "__main__":
    raise SystemExit(main())
