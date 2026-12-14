"""建管理员账号（#51）：`python scripts/create_admin.py`。

v0.2 没有注册管理员的 HTTP 入口，这是**唯一**的提权方式：只能由能读写服务器环境的人执行。
密码交互输入、不回显、不落历史文件；已有邮箱一律拒绝，不会静默把普通用户变成管理员。
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import replace
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:  # 允许 `python scripts/create_admin.py` 直接运行
    sys.path.insert(0, str(_ROOT))

from app.core.config import Settings  # noqa: E402
from app.core.errors import ApiError  # noqa: E402
from app.db.engine import Database, DatabaseStartupError  # noqa: E402
from app.services.admin import create_admin  # noqa: E402


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="建一个 DrawrtAI 管理员账号（交互输入密码）。",
    )
    parser.add_argument("--email", help="管理员邮箱；不给则交互输入")
    parser.add_argument("--nickname", help="昵称；默认取邮箱 @ 前的部分")
    parser.add_argument(
        "--database-url",
        help="覆盖 .env 里的 DATABASE_URL（排障 / 本地开发用）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    try:
        settings = Settings.from_env()
    except Exception as exc:  # 配置不全时给出人能读懂的提示，而不是栈
        print(f"读取配置失败：{exc}", file=sys.stderr)
        return 1
    if args.database_url:
        settings = replace(settings, database_url=args.database_url)
    if not settings.database_url:
        print(
            "没有 DATABASE_URL。先在 .env 里配好数据库，或用 --database-url 指定。",
            file=sys.stderr,
        )
        return 1

    email = args.email or input("管理员邮箱: ").strip()
    password = getpass.getpass("密码（8–64 字符）: ")
    confirm = getpass.getpass("再输一次: ")
    if password != confirm:
        print("两次输入的密码不一致。", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        database.start()
    except DatabaseStartupError as exc:
        print(f"数据库不可用：{exc}", file=sys.stderr)
        return 1

    try:
        account = create_admin(
            database,
            settings.clock,
            email=email,
            password=password,
            nickname=args.nickname,
            bcrypt_rounds=settings.bcrypt_rounds,
        )
    except ApiError as exc:
        print(f"创建失败：{exc.message}", file=sys.stderr)
        return 1
    finally:
        database.stop()

    print(f"管理员已创建：{account.email}（id={account.id}）")
    print("用这个邮箱在文生图页登录，登录后会进入 /admin.html。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
