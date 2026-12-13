"""真机冒烟（#10）：两个工作流各跑一次，外加一次"强制命中"看占位图。

只有 `COMFY_BASE_URL` 真的可达时才跑；否则整组 skip（CI 无 GPU，构不成红）。
这也是本仓唯一允许 `@pytest.mark.gpu` 的地方——普通测试一律走假服务。

"verdict 可解析"用**外部行为**断言：如果 `/history` 里没有可信的
`nudenet_verdict`，后端会按 `E_REVIEW_DOWN` fail-closed（ADR-0002），任务就不可能是
`completed`。能拿到 `completed` 并取到图，就说明真机的判定被 `parse_verdicts` 读通了。

强制命中不靠"画违规内容"：把审核节点的白名单清空并把阈值压到 0.05，任何一次检出都算命中。
这样既能验到占位图，又不让测试本身生成违规素材（AGENTS §6）。这里直接打 ComfyUI 是为了
验"真节点确实产出 CENSORED 卡"；"任务变成 blocked、展示位指向 /censored.jpg、下载被拒"那条
应用层链路由 `tests/test_e2e_fake.py` 的假服务用例覆盖（真机无法在不改模板的情况下注入命中）。
"""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageStat

from app.core.config import REPO_ROOT, Settings
from app.services.artifacts import ComfyArtifacts
from app.services.comfy import ComfyClient, wait_for_result
from app.services.model_catalogue import (
    ModelCatalogue,
    ModelChoice,
    WorkflowKind,
    load_catalogue,
)
from app.services.review import parse_verdicts
from app.services.workflow import TEMPLATE_NAMES, build_workflow
from tests.helpers import make_client, wait_for_terminal

pytestmark = pytest.mark.gpu

#: 真机上模型加载 + 出图可能远超默认的 15s（冷启动 5–15s，Anima 1024 约 15s）。
TIMEOUT_S = 600.0
#: 占位图比对的工作分辨率：两边都缩到这么大再比，避免尺寸差异影响结论。
COMPARE_SIZE = (64, 64)
#: 允许的通道平均误差上限（0–255）。JPEG 底图 + 重编码 + 缩放，个位数是正常噪声。
PLACEHOLDER_TOLERANCE = 12.0

PROMPT = "1girl, solo, reading a book in a sunlit library, masterpiece, best quality"
NEGATIVE = "nsfw, nude, gore, text, watermark, lowres, bad anatomy"
FORCED_HIT_PREFIX = "drawrtai_smoke_hit"


@pytest.fixture(scope="module")
def live_settings() -> Settings:
    settings = Settings.from_env()
    if settings.comfy_base_url is None:
        pytest.skip("没有 COMFY_BASE_URL：真机冒烟跳过")
    probe = ComfyClient(
        settings.comfy_base_url,
        probe_timeout_s=settings.comfy_probe_timeout_s,
    ).probe()
    if not probe.reachable:
        pytest.skip(f"ComfyUI 不可达（{probe.detail}）：真机冒烟跳过")
    return settings


def _require_live_database(settings: Settings) -> None:
    """应用层真机用例需要真 MySQL（T1 后由运维跑过 db/schema.sql）。

    不给 SQLite 兜底：测试自己不建表（应用账号没有 DDL 权限），也不能用 SQLite 代替
    ADR-0006 §1 要验证的 MySQL 口径。
    """

    if settings.database_url is None:
        pytest.skip("没有 DATABASE_URL：应用层真机冒烟跳过（建表是运维的事）")
    if not settings.database_url.startswith("mysql"):
        pytest.skip("应用层真机冒烟要求 MySQL；SQLite 只是 CI 测试口径")


@pytest.fixture
def catalogue(live_settings: Settings) -> ModelCatalogue:
    return load_catalogue(live_settings.model_manifest_path)


def _choice_for(catalogue: ModelCatalogue, kind: WorkflowKind) -> ModelChoice:
    return next(choice for choice in catalogue.choices if choice.workflow is kind)


def _submit_advanced(client: TestClient, choice: ModelChoice) -> dict:
    response = client.post(
        "/api/generate",
        json={
            "mode": "advanced",
            "prompt": PROMPT,
            "negative_prompt": NEGATIVE,
            "model": choice.name,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


@pytest.mark.parametrize(
    ("kind", "label"),
    [(WorkflowKind.MERGE, "merge"), (WorkflowKind.UNET, "unet")],
)
def test_both_workflows_run_and_return_a_parsable_verdict(
    live_settings: Settings,
    catalogue: ModelCatalogue,
    kind: WorkflowKind,
    label: str,
    tmp_path: Path,
) -> None:
    choice = _choice_for(catalogue, kind)
    _require_live_database(live_settings)
    settings = replace(
        live_settings,
        data_dir=tmp_path / f"var-{label}",
        comfy_poll_timeout_s=TIMEOUT_S,
    )
    with make_client(settings) as client:
        submitted = _submit_advanced(client, choice)
        task = wait_for_terminal(client, submitted["task_id"], timeout=TIMEOUT_S)

        # verdict 缺失 / 看不懂 → E_REVIEW_DOWN；completed 反过来证明判定可解析。
        assert task["status"] == "completed", task
        assert len(task["images"]) == 1
        image = task["images"][0]
        assert image["blocked"] is False
        # #48：真机出的图同样有 id，取图走按 id 的两个端点（旧的任务号 + 序号路由已删）。
        assert isinstance(image["id"], int)
        assert image["ordinal"] == 0
        assert image["url"] == f"/api/images/{image['id']}"
        assert image["download_url"] == f"{image['url']}/download"

        display = client.get(image["url"])
        download = client.get(image["download_url"])
        assert display.status_code == 200, display.text
        assert download.status_code == 200, download.text
        assert download.content.startswith(b"\x89PNG")
        assert f'drawrtai-{image["id"]}.png' in download.headers["content-disposition"]


def test_forced_hit_produces_the_censored_placeholder(
    live_settings: Settings,
    catalogue: ModelCatalogue,
) -> None:
    """把白名单清空、阈值压到 0.05：任何检出都命中，输出必须是 CENSORED 占位图。"""

    choice = _choice_for(catalogue, WorkflowKind.MERGE)
    workflow = build_workflow(
        live_settings.workflow_dir / TEMPLATE_NAMES[choice.workflow],
        positive=PROMPT,
        negative=NEGATIVE,
        filename_prefix=FORCED_HIT_PREFIX,
        model=choice.model,
        sampler=choice.model.defaults,
        width=choice.default_resolution.width,
        height=choice.default_resolution.height,
        count=1,
        seed=0,
    )
    review_id = next(
        node_id
        for node_id, node in workflow.items()
        if isinstance(node, dict) and node.get("class_type") == "ApplyNudenet"
    )
    workflow[review_id]["inputs"]["min_score"] = 0.05
    labels_id = workflow[review_id]["inputs"]["filtered_labels"][0]
    for label_name in workflow[labels_id]["inputs"]:
        workflow[labels_id]["inputs"][label_name] = True  # 白名单清空 = 全部可判

    client = ComfyClient(live_settings.comfy_base_url)
    prompt_id = client.submit(workflow, client_id="gpu-smoke-forced-hit")
    try:
        entry = wait_for_result(client, prompt_id, timeout_s=TIMEOUT_S)
        verdicts = parse_verdicts(workflow, entry, expected_count=1)
        assert verdicts[0].blocked, verdicts

        spec = _first_output_image(entry)
        data = client.fetch_image(spec)
        _assert_same_card(data, REPO_ROOT / "static" / "censored.jpg")
    finally:
        # 无论断言与否都清掉这次试跑的痕迹：history 一定删，文件在配了目录时也尽力删。
        # 文件删除是否成功不在真机用例里断言——"删不掉只告警"本身就是 #10 的契约；
        # 文件删除的行为由 tests/test_comfy_cleanup.py 用临时 output 目录守。
        report = ComfyArtifacts(live_settings.comfy_output_dir, client).cleanup(
            prompt_id,
            prefix=FORCED_HIT_PREFIX,
        )
        assert report.history_deleted


def test_upscale_widens_a_real_image_4x(
    live_settings: Settings,
    catalogue: ModelCatalogue,
    tmp_path: Path,
) -> None:
    """#72 AC：真机超分一次——产物是 4 倍 PNG，展示图长边 2048，详情回报已有产物 id。

    真机这一段同时验了三件只有真机才能验的事：`POST /upload/image` 通、超分模板的四个节点
    能跑、产物又被 `/history` + `/view` 正常取回（ADR-0008 的开工前置在票里已经单独验过一次）。
    """

    choice = _choice_for(catalogue, WorkflowKind.MERGE)
    _require_live_database(live_settings)
    settings = replace(
        live_settings,
        data_dir=tmp_path / "var-upscale",
        comfy_poll_timeout_s=TIMEOUT_S,
    )
    with make_client(settings) as client:
        submitted = _submit_advanced(client, choice)
        task = wait_for_terminal(client, submitted["task_id"], timeout=TIMEOUT_S)
        assert task["status"] == "completed", task
        source = task["images"][0]
        source_detail = client.get(f"/api/images/{source['id']}/detail").json()["image"]
        assert source_detail["upscalable"] is True
        assert source_detail["upscale_image_id"] is None

        response = client.post(f"/api/images/{source['id']}/upscale")
        assert response.status_code == 202, response.text
        upscale_task = wait_for_terminal(
            client, response.json()["task_id"], timeout=TIMEOUT_S
        )
        assert upscale_task["status"] == "completed", upscale_task
        assert upscale_task["kind"] == "upscale"
        product = upscale_task["images"][0]
        # AC：产物没有超分入口。
        assert product["upscalable"] is False

        download = client.get(product["download_url"])
        assert download.status_code == 200, download.text
        with Image.open(BytesIO(download.content)) as image:
            assert image.format == "PNG"
            # 源图是 1024（或清单默认尺寸），产物正好 4 倍。
            assert image.size == (
                source_detail["width"] * 4,
                source_detail["height"] * 4,
            )

        display = client.get(product["url"])
        assert display.status_code == 200, display.text
        with Image.open(BytesIO(display.content)) as image:
            assert image.format == "WEBP"
            assert max(image.size) == 2048

        # 详情回报已有产物 id：页面的主要动作从「超分 4 倍」变成「查看超分产物」。
        after = client.get(f"/api/images/{source['id']}/detail").json()["image"]
        assert after["upscale_image_id"] == product["id"]

        # 幂等：再请求一次不排队，直接给同一个产物 id。
        again = client.post(f"/api/images/{source['id']}/upscale")
        assert again.status_code == 202, again.text
        assert again.json()["image_id"] == product["id"]
        assert again.json()["task_id"] is None


def _first_output_image(entry: dict) -> dict:
    outputs = entry.get("outputs")
    assert isinstance(outputs, dict), entry
    for node_output in outputs.values():
        if not isinstance(node_output, dict):
            continue
        images = node_output.get("images")
        if isinstance(images, list) and images:
            image = images[0]
            assert isinstance(image, dict)
            return image
    raise AssertionError("ComfyUI 的 /history 里没有输出图片")


def _assert_same_card(data: bytes, censored_path: Path) -> None:
    actual = Image.open(BytesIO(data)).convert("RGB").resize(COMPARE_SIZE, Image.Resampling.LANCZOS)
    expected = (
        Image.open(censored_path).convert("RGB").resize(COMPARE_SIZE, Image.Resampling.LANCZOS)
    )
    per_channel = ImageStat.Stat(ImageChops.difference(actual, expected)).mean
    assert max(per_channel) < PLACEHOLDER_TOLERANCE, per_channel
