r"""把 `data/lexicon/tags.json` 幂等导入运行时数据库（#105，ADR-0009 §2 决定 10）。

用法（在仓库根）：

    .\.venv\Scripts\python.exe scripts\lexicon\seed.py
    .\.venv\Scripts\python.exe scripts\lexicon\seed.py --seed data\lexicon\tags.json

只插缺失 id，不覆盖管理员改过的行；应用启动不会自动 seed（避免把管理员删掉的词种回来）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.config import Settings  # noqa: E402
from app.db.engine import Database, DatabaseStartupError  # noqa: E402
from app.services.lexicon import LexiconSeedError, import_seed  # noqa: E402

DEFAULT_SEED = REPO_ROOT / "data" / "lexicon" / "tags.json"


def main(
    argv: list[str] | None = None, *, settings: Settings | None = None
) -> int:
    parser = argparse.ArgumentParser(description="Import the lexicon seed into the database")
    parser.add_argument(
        "--seed",
        type=Path,
        default=DEFAULT_SEED,
        help="词库种子 JSON 路径（默认 data/lexicon/tags.json）",
    )
    args = parser.parse_args(argv)
    resolved = settings or Settings.from_env()
    db = Database(resolved)
    try:
        try:
            db.start()
        except DatabaseStartupError as exc:
            print(f"lexicon seed: {exc}", file=sys.stderr)
            return 1
        try:
            result = import_seed(db, resolved.clock, args.seed)
        except LexiconSeedError as exc:
            print(f"lexicon seed: {exc}", file=sys.stderr)
            return 1
        print(
            "词库种子导入完成："
            f"inserted={result.inserted} skipped={result.skipped} version={result.version}"
        )
        return 0
    finally:
        db.stop()


if __name__ == "__main__":
    raise SystemExit(main())
