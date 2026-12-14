"""测试共用的小工具：轮询任务到终态、等某个条件成立、断言静态模块的 MIME、
以及 v0.2 起"带登录态"的 TestClient 工厂。"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.core.config import Settings
from app.db.models import AppUser, Message
from app.main import create_app
from tests.fake_comfy import SUCCESS

TERMINAL = {"completed", "failed", "blocked"}

#: 默认测试账号：同一个 `settings` 上的多个 client 共用它（重复注册时自动退回登录）。
TEST_EMAIL = "tester@example.com"
TEST_PASSWORD = "test-password-123"


def error_code(response: Any) -> str:
    """错误响应里的稳定错误码；断言码而不是文案。"""

    return str(response.json()["error"]["code"])


def promote_to_admin(client: TestClient, *, email: str = TEST_EMAIL) -> None:
    """测试里没有别的办法造 admin（#51 的脚本是给运维用的），直接改库。"""

    with client.app.state.runtime.db.session_factory() as session:
        session.execute(update(AppUser).where(AppUser.email == email).values(role="admin"))
        session.commit()


def user_messages(client: TestClient, user_id: int) -> list[Message]:
    """直接读 `message` 表（按 id 升序），用于断言"管理员操作确实写了一行"。"""

    with client.app.state.runtime.db.session_factory() as session:
        return list(
            session.scalars(
                select(Message).where(Message.user_id == user_id).order_by(Message.id)
            ).all()
        )


def delete_account(client: TestClient) -> None:
    """注销当前登录账号（ADR-0006 §7）：「数据没了、作品还在」的用例都从这里走。"""

    response = client.post(
        "/api/account/delete", json={"password": TEST_PASSWORD, "confirmation": "删除"}
    )
    assert response.status_code == 204, response.text


def sqlite_database_url(directory: Path, *, filename: str = "drawrtai-test.sqlite3") -> str:
    """测试库 URL：`directory` 下的 SQLite **文件**库（ADR-0006 §1，内存库跨线程不可用）。"""

    return f"sqlite+pysqlite:///{(directory / filename).as_posix()}"

# RFC 9239 推荐 `text/javascript`；`application/javascript` 是历史遗留值，浏览器同样接受。
# Starlette 的 FileResponse 用 `mimetypes.guess_type()` 决定 MIME，而它**在 Windows 上读注册表**，
# 于是同一份静态文件在 Linux/CI 上是前者、在某些 Windows 机器上是后者（#26）。
JS_MIME_TYPES = frozenset({"text/javascript", "application/javascript"})


def assert_javascript_content_type(content_type: str, *, label: str = "") -> None:
    """断言一个响应头是**合法的 JS MIME**——两种合法值之一，不是"任意 content-type"。

    #26 的教训：写死 `text/javascript` 会在 Windows 上必红，而 CI 在 Linux 上永远看不见。
    放宽成"任意"又会放走 `text/plain`（浏览器把它当纯文本，页面静默报废），所以这里只认白名单。
    """

    bare = content_type.split(";")[0].strip().lower()
    assert bare in JS_MIME_TYPES, (
        f"{label or 'JS 模块'}的 content-type 是 {content_type!r}，不是合法的 JS MIME"
    )


def wait_for_terminal(
    client: TestClient, task_id: str, timeout: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200, response.text
        payload = response.json()
        if payload["status"] in TERMINAL:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有结束")


def wait_until(probe: Callable[[], bool], timeout: float = 10.0) -> None:
    """轮询到条件成立为止；超时抛断言（而不是静默继续，免得后面的断言更难读）。"""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(0.01)
    raise AssertionError("条件在超时前没有成立")


def image_rows(client: TestClient) -> list[dict[str, Any]]:
    """直接读 `image` 表。

    列表接口（#50）只返回卡片字段、不返回正负提示词与任务号；要断言这些内部列时仍从这里看。
    调用方拿到的是 `dict` 而不是 ORM 行，断言不依赖 SQLAlchemy 的类型。
    """

    with client.app.state.runtime.db.engine.connect() as connection:
        result = connection.execute(text("SELECT * FROM image ORDER BY ordinal, id"))
        return [dict(row._mapping) for row in result]


def image_original_path(settings: Settings, image_id: int) -> Path:
    """PNG 原件的磁盘路径（`var/images/<id>.png`）——与 `ImageStore` 的布局同源。"""

    return settings.data_dir / "images" / f"{image_id}.png"


def image_display_path(settings: Settings, image_id: int) -> Path:
    """展示图的磁盘路径（`var/cache/<id>.webp`）。"""

    return settings.data_dir / "cache" / f"{image_id}.webp"


def generate_task(
    client: TestClient,
    fake_comfy: Any,
    *,
    scenario: str = SUCCESS,
    count: int = 1,
    expected_status: str | None = "completed",
    prompt: str = "a cat reading a book in a library",
    **payload: Any,
) -> dict[str, Any]:
    """跑一次生成到终态并返回任务响应。

    默认断言 `completed`；命中审核的剧本用 `expected_status="blocked"`，只关心终态时传 `None`。
    """

    fake_comfy.fake.reset(scenario)
    body: dict[str, Any] = {"prompt": prompt, "count": count}
    body.update(payload)
    response = client.post("/api/generate", json=body)
    assert response.status_code == 202, response.text
    task = wait_for_terminal(client, response.json()["task_id"])
    if expected_status is not None:
        assert task["status"] == expected_status, task
    return task


def freeze_user(
    client: TestClient, email: str, *, frozen_at: datetime | None = None
) -> None:
    """测试里没有管理端点（#51）：直接改库把账号冻结。"""

    with client.app.state.runtime.db.session_factory() as session:
        session.execute(
            update(AppUser)
            .where(AppUser.email == email)
            .values(status="frozen", frozen_reason="测试冻结", frozen_at=frozen_at)
        )
        session.commit()


def travel(
    client: TestClient,
    clock: Any,
    seconds: float,
    *,
    email: str = TEST_EMAIL,
    password: str = TEST_PASSWORD,
) -> None:
    """推进注入时钟并重新登录一次。

    会话本身也是 7 天滑动过期（ADR-0006 §3）：时间跳得太远时下一个请求会先撞 401。
    需要断言保留期 / 墓碑的用例都先走这里，让断言只盯图片生命周期。
    """

    clock.advance(seconds)
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text


def authenticate(
    client: TestClient, *, email: str = TEST_EMAIL, password: str = TEST_PASSWORD
) -> dict[str, Any]:
    """注册（或登录）一个测试账号，返回用户快照；cookie 落在 client 里。"""

    response = client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )
    if response.status_code == 409:
        response = client.post(
            "/api/auth/login", json={"email": email, "password": password}
        )
    assert response.status_code in (200, 201), response.text
    return dict(response.json()["user"])


@contextmanager
def make_client(
    settings: Settings,
    *,
    reviewer: Any = None,
    login: bool = True,
    email: str = TEST_EMAIL,
    password: str = TEST_PASSWORD,
    **client_kwargs: Any,
) -> Iterator[TestClient]:
    """起一个 TestClient；默认先登录（ADR-0006 后果：v0.1 用例不再匿名）。

    `login=False` 给"游客视角"用（401 文案、登录框行为）。启动就失败的用例
    （坏 DATABASE_URL / 坏模板）不要用它：`__enter__` 会先抛 RuntimeError。
    """

    app = create_app(settings, reviewer=reviewer)
    with TestClient(app, **client_kwargs) as client:
        if login:
            authenticate(client, email=email, password=password)
        yield client