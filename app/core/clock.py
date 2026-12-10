"""可注入时钟（#46）：测试不直接读系统时钟。

约定（ADR-0006 §5）：应用层只构造 **naive UTC**（`datetime.now(UTC).replace(tzinfo=None)`），
不把 aware datetime 交给驱动——PyMySQL 对带 `tzinfo` 的值按字面量写入、不做换算。
后续的会话过期、图片保留期都从这里取 `now`，测试用 `FrozenClock` 固定时间，不依赖真实时钟。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    """取"现在"的唯一入口；实现必须返回 naive UTC。"""

    def now(self) -> datetime: ...


class SystemClock:
    """生产实现：当前 UTC，去掉 tzinfo 后交给数据库。"""

    def now(self) -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)


def _as_naive_utc(value: datetime) -> datetime:
    """把任意 datetime 归一成 naive UTC；naive 输入按 UTC 解释。"""

    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


@dataclass(slots=True)
class FrozenClock:
    """测试实现：从一个固定时刻开始，只按 `advance()` 前进。"""

    current: datetime = field(default_factory=lambda: datetime(2026, 1, 1))

    def __post_init__(self) -> None:
        self.current = _as_naive_utc(self.current)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)