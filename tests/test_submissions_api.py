"""#73 投稿：从资产进待审、配额 / 锁定、撤回、L1 与审阅副本。

接缝与 #71 资产一致：**应用 HTTP 行为 + 文件型 SQLite**；不 sleep，不碰真实 ComfyUI。
拒绝 / 通过由测试直接改库模拟（审批流是 #74 的票）。
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.core.config import Settings
from app.db.models import Submission
from app.services.submissions import SubmissionLimit
from app.services.text_gate import CloudReviewerUnavailable
from tests.fake_comfy import FakeComfyServer
from tests.helpers import (
    TEST_EMAIL,
    TEST_PASSWORD,
    error_code,
    freeze_user,
    generate_task,
    image_display_path,
    make_client,
    promote_to_admin,
)


class _UnavailableReviewer:
    """云端复核不可用的桩：只用于 `text_degraded`（ADR-0007 §8）。"""

    def review(self, _text: str) -> None:
        raise CloudReviewerUnavailable("timeout")


def _asset(client: TestClient, fake_comfy: FakeComfyServer, count: int = 1) -> list[int]:
    """生成 `count` 张图并全部加入资产，返回**资产 id** 列表（asset 行主键，投稿用）。"""

    task = generate_task(client, fake_comfy, count=count)
    asset_ids: list[int] = []
    for image in task["images"]:
        response = client.put(f"/api/assets/{image['id']}")
        assert response.status_code == 200, response.text
        # #96：卡片的 `id` 是图片 id，`asset_id` 才是 asset 行主键；投稿只认后者。
        asset_ids.append(int(response.json()["asset"]["asset_id"]))
    return asset_ids


def _submit(
    client: TestClient,
    asset_id: int,
    *,
    title: str = "晚风里的图书馆",
    description: str | None = "一张安静的插画",
    hide_prompt: bool = False,
):
    return client.post(
        "/api/submissions",
        json={
            "asset_id": asset_id,
            "title": title,
            "description": description,
            "hide_prompt": hide_prompt,
        },
    )


def _submissions(client: TestClient) -> list[dict[str, object]]:
    response = client.get("/api/submissions")
    assert response.status_code == 200, response.text
    return list(response.json()["submissions"])


def _rows(client: TestClient) -> list[Submission]:
    with client.app.state.runtime.db.session_factory() as session:
        return list(session.scalars(select(Submission).order_by(Submission.id)).all())


def _set_status(
    client: TestClient,
    submission_id: int,
    status: str,
    reason: str | None = None,
) -> None:
    with client.app.state.runtime.db.session_factory() as session:
        session.execute(
            update(Submission)
            .where(Submission.id == submission_id)
            .values(status=status, reason=reason)
        )
        session.commit()


def test_create_pending_copies_display_bytes_and_lists_it(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：资产投稿成功即 pending；审阅副本是展示图字节直拷；我的投稿能读回。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = _submit(client, asset_id)

        assert response.status_code == 201, response.text
        submission = response.json()["submission"]
        assert submission["status"] == "pending"
        assert submission["asset_id"] == asset_id
        assert submission["attempt_no"] == 1
        assert submission["text_degraded"] is False
        assert submission["work_id"] is None
        assert submission["url"] == f"/api/images/{submission['image_id']}"
        assert datetime.fromisoformat(submission["created_at"])

        rows = _rows(client)
        assert len(rows) == 1
        row = rows[0]
        # 审阅副本：展示图字节直拷（ADR-0007 §5），不是重新转码。
        assert row.review_image_path is not None
        copy = settings.data_dir / "works" / "pending" / f"{row.id}.webp"
        assert Path(row.review_image_path) == copy
        assert copy.read_bytes() == image_display_path(settings, row.image_id).read_bytes()
        # 元数据快照抄进投稿行，供审批页与作品详情使用。
        assert row.model and row.model_name
        assert row.positive_prompt and row.negative_prompt is not None
        assert row.steps >= 1 and row.width == 1024 and row.height == 1024

        listed = _submissions(client)
        assert [item["id"] for item in listed] == [submission["id"]]
        assert listed[0]["title"] == "晚风里的图书馆"


def test_hide_prompt_never_stores_the_prompts(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：`hide_prompt=true` 时快照里的正负提示词是 NULL，不是"存着不返回"。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = _submit(client, asset_id, hide_prompt=True)

        assert response.status_code == 201, response.text
        assert response.json()["submission"]["hide_prompt"] is True
        row = _rows(client)[0]
        assert row.hide_prompt is True
        assert row.positive_prompt is None
        assert row.negative_prompt is None


def test_submission_requires_a_live_owned_asset(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：只投资产里的自产图；没入资产 / 别人的 / 已移出的资产都是 404。"""

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy)
        image = task["images"][0]
        image_id = int(image["id"])

        # 没入资产：不能投。
        not_asset = _submit(client, image_id)
        assert not_asset.status_code == 404
        assert error_code(not_asset) == "E_NOT_FOUND"

        added = client.put(f"/api/assets/{image_id}")
        assert added.status_code == 200, added.text
        asset_id = int(added.json()["asset"]["asset_id"])
        # 别人看不到、也不能投我的资产。
        with make_client(settings, email="other@example.com", password=TEST_PASSWORD) as other:
            assert other.get("/api/submissions").json()["submissions"] == []
            assert _submit(other, asset_id).status_code == 404

        # 移出资产后同样不能投。移出端点认的是图片 id，不是资产 id（#96）。
        removed = client.delete(f"/api/assets/{image_id}")
        assert removed.status_code == 204
        assert _submit(client, asset_id).status_code == 404
        assert _rows(client) == []


def test_submission_uses_the_asset_row_id_not_the_image_id(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """#96 回归：两张图只加第二张时，asset 行主键与图片 id 不相等。

    用户手里只有 `GET /api/assets` 的卡片：投稿必须用卡片的 `asset_id`（asset 行主键）；
    把卡片的 `id`（图片 id）当 `asset_id` 传 → `404 E_NOT_FOUND`。真库上两套编号不相等，
    曾经的测试 helper 把响应里的 `id` 当资产 id 用（旧库恰好相等），所以整片投稿 404。
    """

    with make_client(settings) as client:
        task = generate_task(client, fake_comfy, count=2)
        second = task["images"][1]

        added = client.put(f"/api/assets/{second['id']}")
        assert added.status_code == 200, added.text
        card = added.json()["asset"]
        assert card["id"] == second["id"]
        # 这是本用例的全部意义：两套编号真的不相等（相等的话下面的 404 断言会失效）。
        assert card["asset_id"] != card["id"]

        # 列表与加入结果给的是同一个 asset_id。
        listed = client.get("/api/assets").json()["assets"]
        assert [item["asset_id"] for item in listed] == [card["asset_id"]]

        # 卡片 `id` 当 asset_id：404（没有这张资产），不是 500、也不是投成另一张图。
        wrong = _submit(client, int(card["id"]))
        assert wrong.status_code == 404, wrong.text
        assert error_code(wrong) == "E_NOT_FOUND"
        assert _rows(client) == []

        # 卡片 `asset_id`：201，响应里的两套编号各自对得上。
        response = _submit(client, int(card["asset_id"]))
        assert response.status_code == 201, response.text
        submission = response.json()["submission"]
        assert submission["asset_id"] == card["asset_id"]
        assert submission["image_id"] == card["id"]


def test_l1_blocked_title_creates_no_row_and_no_copy(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：标题 / 描述过 L1；命中 422，不落行、不落副本、不耗次数。"""

    blocklist = settings.data_dir / "moderation" / "blocklist.txt"
    blocklist.parent.mkdir(parents=True, exist_ok=True)
    blocklist.write_text("sexual\tsyntheticword\n", encoding="utf-8")

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = _submit(client, asset_id, title="syntheticword 的午后")

        assert response.status_code == 422
        assert error_code(response) == "E_BLOCKED_TEXT"
        assert _rows(client) == []
        works = settings.data_dir / "works" / "pending"
        assert not works.exists() or list(works.iterdir()) == []


def test_text_gate_degraded_is_recorded(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：云端复核不可用时放行，但 `text_degraded` 落库（审批页必须标出）。"""

    with make_client(settings, reviewer=_UnavailableReviewer()) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = _submit(client, asset_id)

        assert response.status_code == 201, response.text
        assert response.json()["submission"]["text_degraded"] is True
        assert _rows(client)[0].text_degraded is True


def test_admin_cannot_submit_but_frozen_user_can_still_read(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """ADR-0007 §2：管理员不能投稿；冻结账号只能读不能写。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]

        promote_to_admin(client)
        forbidden = _submit(client, asset_id)
        assert forbidden.status_code == 403
        assert error_code(forbidden) == "E_FORBIDDEN"

        freeze_user(client, TEST_EMAIL)
        frozen = _submit(client, asset_id)
        assert frozen.status_code == 403
        assert error_code(frozen) == "E_ACCOUNT_FROZEN"
        assert client.get("/api/submissions").status_code == 200


def test_pending_limit_and_one_active_submission_per_asset(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：pending ≤ `SUBMIT_PENDING_MAX`；同一资产同时只能有一条 pending。"""

    with make_client(replace(settings, submit_pending_max=1)) as client:
        asset_ids = _asset(client, fake_comfy, count=2)
        assert _submit(client, asset_ids[0]).status_code == 201

        duplicate = _submit(client, asset_ids[0])
        assert duplicate.status_code == 409
        assert error_code(duplicate) == "E_SUBMIT_LIMIT"
        assert duplicate.json()["error"]["detail"]["reason"] == "duplicate"

        limited = _submit(client, asset_ids[1])
        assert limited.status_code == 409
        assert error_code(limited) == "E_SUBMIT_LIMIT"
        assert limited.json()["error"]["detail"]["reason"] == "pending"


def test_approved_limit_blocks_new_submissions(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：已上架作品达 `SUBMIT_APPROVED_MAX` 后不能再投（409，reason=approved）。"""

    with make_client(replace(settings, submit_approved_max=1)) as client:
        asset_ids = _asset(client, fake_comfy, count=2)
        first = _submit(client, asset_ids[0]).json()["submission"]
        _set_status(client, first["id"], "approved")

        limited = _submit(client, asset_ids[1])
        assert limited.status_code == 409, limited.text
        assert error_code(limited) == "E_SUBMIT_LIMIT"
        assert limited.json()["error"]["detail"]["reason"] == "approved"


def test_concurrent_duplicate_submissions_leave_exactly_one_row(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：并发重复提交也不能出现两条 pending；服务层的锁负责这个窗口。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        owner_id = int(client.get("/api/auth/me").json()["user"]["id"])
        runtime = client.app.state.runtime
        barrier = threading.Barrier(2)

        def attempt() -> str:
            barrier.wait(timeout=5)
            try:
                runtime.submissions.create(
                    owner_id,
                    role="user",
                    asset_id=asset_id,
                    title="并发投稿",
                    description=None,
                    hide_prompt=False,
                )
            except SubmissionLimit as exc:
                return exc.reason
            return "created"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(lambda _: attempt(), range(2)))

        assert outcomes == ["created", "duplicate"]
        assert len(_rows(client)) == 1


def test_rejected_submission_must_change_before_resubmitting(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：被拒后可重投，但必须改标题或描述；改了就能再进 pending。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        first = _submit(client, asset_id).json()["submission"]
        _set_status(client, first["id"], "rejected", "构图不合适")

        unchanged = _submit(client, asset_id)
        assert unchanged.status_code == 400
        assert error_code(unchanged) == "E_BAD_REQUEST"

        changed = _submit(client, asset_id, description="换了一个更安静的构图")
        assert changed.status_code == 201, changed.text
        assert changed.json()["submission"]["attempt_no"] == 2
        assert changed.json()["submission"]["status"] == "pending"


def test_three_rejections_lock_the_asset_but_withdraw_does_not(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：同一资产累计被拒 3 次后锁定；withdrawn 不算被拒。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]

        # 先投一次再撤回：撤回不算拒绝，也不会锁。
        first = _submit(client, asset_id).json()["submission"]
        assert (
            client.post(f"/api/submissions/{first['id']}/withdraw").status_code == 200
        )
        again = _submit(client, asset_id)
        assert again.status_code == 201
        second = again.json()["submission"]

        for index in range(2):
            _set_status(client, second["id"], "rejected", f"理由 {index}")
            changed = _submit(client, asset_id, title=f"第 {index + 2} 次投稿")
            assert changed.status_code == 201, changed.text
            second = changed.json()["submission"]

        # 第三次拒绝后到达上限：再投直接被锁。
        _set_status(client, second["id"], "rejected", "第三次拒绝")
        locked = _submit(client, asset_id, title="第四次投稿")
        assert locked.status_code == 409
        assert locked.json()["error"]["detail"]["reason"] == "locked"


def test_withdraw_only_pending_deletes_the_review_copy(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：只有 pending 能撤回；撤回删审阅副本；重复撤回幂等；别人的投稿 404。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        submission = _submit(client, asset_id).json()["submission"]
        copy = settings.data_dir / "works" / "pending" / f"{submission['id']}.webp"
        assert copy.is_file()

        first = client.post(f"/api/submissions/{submission['id']}/withdraw")
        assert first.status_code == 200, first.text
        assert first.json()["submission"]["status"] == "withdrawn"
        assert not copy.exists()

        second = client.post(f"/api/submissions/{submission['id']}/withdraw")
        assert second.status_code == 200
        assert second.json()["submission"]["status"] == "withdrawn"

        approved = _submit(client, asset_id, title="再来一次").json()["submission"]
        _set_status(client, approved["id"], "approved")
        refused = client.post(f"/api/submissions/{approved['id']}/withdraw")
        assert refused.status_code == 400
        assert error_code(refused) == "E_BAD_REQUEST"

        with make_client(settings, email="other@example.com", password=TEST_PASSWORD) as other:
            assert (
                other.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 404
            )


def test_list_is_owned_and_newest_first(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC：我的投稿只含自己的；最新在前（状态字段完整）。"""

    with make_client(settings) as client:
        asset_ids = _asset(client, fake_comfy, count=2)
        first = _submit(client, asset_ids[0]).json()["submission"]
        second = _submit(client, asset_ids[1], title="第二张").json()["submission"]

        rows = _submissions(client)
        assert [item["id"] for item in rows] == [second["id"], first["id"]]
        assert {item["status"] for item in rows} == {"pending"}

        with make_client(settings, email="other@example.com", password=TEST_PASSWORD) as other:
            assert other.get("/api/submissions").json()["submissions"] == []


@pytest.mark.parametrize(
    ("title", "description", "field"),
    [
        ("   ", None, "title"),
        ("x" * 41, None, "title"),
        ("正常标题", "x" * 301, "description"),
    ],
)
def test_invalid_text_is_rejected(
    settings: Settings,
    fake_comfy: FakeComfyServer,
    title: str,
    description: str | None,
    field: str,
) -> None:
    """空白标题 / 超长标题 / 超长描述：400 `E_BAD_REQUEST`，不落行。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = _submit(client, asset_id, title=title, description=description)

        assert response.status_code == 400
        assert error_code(response) == "E_BAD_REQUEST"
        assert field in response.text
        with client.app.state.runtime.db.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(Submission)) == 0


def test_surrounding_whitespace_does_not_count_toward_the_title_limit(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """标题先去空白再判长度：40 字正文带首尾空格仍是合法标题（docs/api.md §5.2）。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        title = "x" * 40
        response = _submit(client, asset_id, title="  " + title + "  ")

        assert response.status_code == 201, response.text
        assert response.json()["submission"]["title"] == title


def test_extra_fields_are_forbidden(settings: Settings, fake_comfy: FakeComfyServer) -> None:
    """请求体严格（`extra="forbid"`）：前端不能偷偷传 image_id 绕过资产入口。"""

    with make_client(settings) as client:
        asset_id = _asset(client, fake_comfy)[0]
        response = client.post(
            "/api/submissions",
            json={"asset_id": asset_id, "title": "标题", "image_id": 1},
        )
        # 应用的异常处理器把 pydantic 校验失败统一映射成 400 E_BAD_REQUEST。
        assert response.status_code == 400
        assert error_code(response) == "E_BAD_REQUEST"


def test_withdraw_counts_toward_the_per_asset_attempt_limit(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#84）：撤回也算一次投稿；累计到 `SUBMIT_ATTEMPT_MAX` 后锁定，理由 `attempts`。"""

    with make_client(replace(settings, submit_attempt_max=2)) as client:
        asset_id = _asset(client, fake_comfy)[0]

        first = _submit(client, asset_id).json()["submission"]
        assert client.post(f"/api/submissions/{first['id']}/withdraw").status_code == 200

        second = _submit(client, asset_id)
        assert second.status_code == 201, second.text
        assert second.json()["submission"]["attempt_no"] == 2
        assert (
            client.post(
                f"/api/submissions/{second.json()['submission']['id']}/withdraw"
            ).status_code
            == 200
        )

        blocked = _submit(client, asset_id)
        assert blocked.status_code == 409, blocked.text
        assert error_code(blocked) == "E_SUBMIT_LIMIT"
        assert blocked.json()["error"]["detail"]["reason"] == "attempts"
        assert blocked.json()["error"]["detail"]["max"] == 2


def test_rejections_also_count_toward_the_attempt_limit(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#84）：被拒同样计数；不到 3 次被拒时，先由累计次数兜住（reason=attempts）。"""

    with make_client(replace(settings, submit_attempt_max=2)) as client:
        asset_id = _asset(client, fake_comfy)[0]

        first = _submit(client, asset_id).json()["submission"]
        _set_status(client, first["id"], "rejected", "构图不合适")

        second = _submit(client, asset_id, title="换一个标题")
        assert second.status_code == 201, second.text
        _set_status(client, second.json()["submission"]["id"], "rejected", "还是不行")

        blocked = _submit(client, asset_id, title="再换一个标题")
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["detail"]["reason"] == "attempts"


def test_history_is_pruned_to_the_configured_size(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#84）：每用户只留最近 `SUBMIT_HISTORY_MAX` 条已终结历史，列表有上界。"""

    with make_client(replace(settings, submit_history_max=2)) as client:
        asset_id = _asset(client, fake_comfy)[0]
        ids: list[int] = []

        for _ in range(5):
            submission = _submit(client, asset_id).json()["submission"]
            ids.append(submission["id"])
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        # 最近 2 条历史 + 该资产的最新一条（两者有重叠，所以是 3 条）。
        rows = _rows(client)
        assert [row.id for row in rows] == ids[-3:]
        assert len(_submissions(client)) == 3


def test_pruning_keeps_the_latest_row_per_asset_so_attempts_stay_monotonic(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """清理不能把某资产的计数清零：每条资产的最新一行永不删，`attempt_no` 因此单调。"""

    with make_client(replace(settings, submit_history_max=1)) as client:
        first_asset, second_asset = _asset(client, fake_comfy, count=2)

        first = _submit(client, first_asset).json()["submission"]
        assert client.post(f"/api/submissions/{first['id']}/withdraw").status_code == 200

        # 用另一张资产把历史挤满，第一张资产的行会被清理挤到边界上。
        for _ in range(3):
            submission = _submit(client, second_asset).json()["submission"]
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        again = _submit(client, first_asset)
        assert again.status_code == 201, again.text
        assert again.json()["submission"]["attempt_no"] == 2


def test_pruned_rows_take_their_review_copies_with_them(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """AC（#84）：物理删行时把残留的审阅副本一并删掉。"""

    with make_client(replace(settings, submit_history_max=1)) as client:
        asset_id = _asset(client, fake_comfy)[0]

        first = _submit(client, asset_id).json()["submission"]
        first_copy = settings.data_dir / "works" / "pending" / f"{first['id']}.webp"
        assert first_copy.is_file()
        # 撤回时删副本失败（或者审批面下架）会留下"行已终结、副本还在"的残留；直接改状态模拟它。
        _set_status(client, first["id"], "withdrawn")

        for _ in range(2):
            submission = _submit(client, asset_id).json()["submission"]
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        assert first["id"] not in [row.id for row in _rows(client)]
        assert not first_copy.exists()


def test_pruning_never_drops_rejected_rows_so_the_rejection_lock_survives(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """自审回归（#84）：清理只删 withdrawn；被拒行是「3 次锁定」的记忆，删了锁定就被清零。"""

    with make_client(
        replace(settings, submit_history_max=1, submit_attempt_max=99)
    ) as client:
        locked_asset, churn_asset = _asset(client, fake_comfy, count=2)

        for index in range(3):
            submission = _submit(client, locked_asset, title=f"第 {index + 1} 次").json()[
                "submission"
            ]
            _set_status(client, submission["id"], "rejected", f"理由 {index}")

        # 用另一张资产把清理窗口挤满：rejected 行必须原样留着。
        for _ in range(3):
            submission = _submit(client, churn_asset).json()["submission"]
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        still_locked = _submit(client, locked_asset, title="第 4 次")
        assert still_locked.status_code == 409, still_locked.text
        assert still_locked.json()["error"]["detail"]["reason"] == "locked"


def test_resubmit_must_still_change_text_after_history_is_pruned(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """自审回归（#84）：「被拒后必须改文案」靠 rejected 行记忆，清理后仍然生效。"""

    with make_client(replace(settings, submit_history_max=1)) as client:
        rejected_asset, churn_asset = _asset(client, fake_comfy, count=2)
        keep_title = "一直用这个标题"

        rejected = _submit(client, rejected_asset, title=keep_title).json()["submission"]
        _set_status(client, rejected["id"], "rejected", "构图不合适")

        for _ in range(3):
            submission = _submit(client, churn_asset).json()["submission"]
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        unchanged = _submit(client, rejected_asset, title=keep_title)
        assert unchanged.status_code == 400, unchanged.text
        assert error_code(unchanged) == "E_BAD_REQUEST"


def test_pruning_keeps_pending_and_approved_rows(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """自审回归（#84）：清理只碰 withdrawn，pending / approved 一条都不删。"""

    with make_client(replace(settings, submit_history_max=1)) as client:
        pending_asset, approved_asset, churn_asset = _asset(
            client, fake_comfy, count=3
        )

        pending = _submit(client, pending_asset).json()["submission"]
        approved = _submit(client, approved_asset).json()["submission"]
        _set_status(client, approved["id"], "approved")

        for _ in range(3):
            submission = _submit(client, churn_asset).json()["submission"]
            assert (
                client.post(f"/api/submissions/{submission['id']}/withdraw").status_code
                == 200
            )

        keep = {row.id for row in _rows(client)}
        assert pending["id"] in keep
        assert approved["id"] in keep
