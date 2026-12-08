"""#7 提示词改写与强制负向词：全部通过 HTTP 接口断言"送去 ComfyUI 的提示词长什么样"。

三条不能破的线：

1. 强制负向词固定在用户负向词之前，用户既覆盖不掉、也从响应里看不到；
2. 普通模式必须由云端 LLM 按所选模型类型的模板改写，改写结果只读回传给页面；
3. 改写失败就是 `E_LLM_TIMEOUT`（504），任务不创建——**绝不静默退回原始输入**。

云端 LLM 由 `tests/fake_llm.py` 提供真实 HTTP 假服务（与 `fake_comfy.py` 同构），
所以"发给模型的是什么模板/什么文本"也能当外部行为断言。
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import prompt_fingerprint
from app.main import create_app
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.fake_llm import FAKE_NEGATIVE, GARBAGE, REFUSAL, TIMEOUT, FakeLlmServer
from tests.helpers import wait_until

# 契约固定值（AC）：强制负向词一个都不能少、顺序不动。
MANDATORY_NEGATIVES = "nsfw, nude, naked, explicit, gore, blood, guro"


def submit(client: TestClient, **payload: Any) -> Any:
    body: dict[str, Any] = {"prompt": "a cat reading a book in a library"}
    body.update(payload)
    return client.post("/api/generate", json=body)


def prompt_texts(fake_comfy: FakeComfyServer, index: int = 0) -> tuple[str, str]:
    """从送去 ComfyUI 的工作流里取（正向, 负向）文本：跟着 KSampler 的连线走，不猜节点 id。"""

    workflow = fake_comfy.fake.requests[index]["prompt"]
    sampler = next(
        node for node in workflow.values() if node.get("class_type") == "KSampler"
    )
    inputs = sampler["inputs"]
    positive = workflow[inputs["positive"][0]]["inputs"]["text"]
    negative = workflow[inputs["negative"][0]]["inputs"]["text"]
    return positive, negative


# ---- 强制负向词 ---------------------------------------------------------------


def test_mandatory_negatives_lead_the_user_negatives(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：强制负向词静默追加在用户负向词之前，两种模式都一样。"""

    fake_comfy.fake.reset(SUCCESS)
    response = submit(
        client,
        mode="advanced",
        prompt="a quiet lake at dawn",
        negative_prompt="lowres, blurry",
    )
    assert response.status_code == 202, response.text
    wait_until(lambda: len(fake_comfy.fake.requests) == 1)

    positive, negative = prompt_texts(fake_comfy)
    assert positive == "a quiet lake at dawn"
    assert negative == f"{MANDATORY_NEGATIVES}, lowres, blurry"
    assert MANDATORY_NEGATIVES not in response.text


def test_user_cannot_override_or_duplicate_a_mandatory_term(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：用户自己写 nsfw 也覆盖不掉它——词条仍然在前，只是不重复。"""

    fake_comfy.fake.reset(SUCCESS)
    submit(
        client,
        mode="advanced",
        prompt="a quiet lake at dawn",
        negative_prompt="Nsfw, blurry",
    )
    wait_until(lambda: len(fake_comfy.fake.requests) == 1)

    _, negative = prompt_texts(fake_comfy)
    assert negative == f"{MANDATORY_NEGATIVES}, blurry"


def test_mandatory_negatives_apply_without_a_user_negative(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    fake_comfy.fake.reset(SUCCESS)
    assert submit(client, mode="advanced", prompt="a quiet lake at dawn").status_code == 202
    wait_until(lambda: len(fake_comfy.fake.requests) == 1)

    _, negative = prompt_texts(fake_comfy)
    assert negative == MANDATORY_NEGATIVES


# ---- 普通模式改写 -------------------------------------------------------------

#: Anima 的 Danbooru 写法：score 前缀（AC 原文"score 前缀 + 自然语言段落"）。
ANIMA_POSITIVE_PREFIX = "masterpiece, best quality, score_9"

#: 四套类型模板各自的识别词：模板就是发给模型的那段 system 提示词。
TYPE_MARKERS = (
    ("Anima_base-v1.0", "Anima"),
    ("WAI-illustrious_v17.0", "Illustrious"),
    ("JuggernautXL_Ragnarok", "SDXL"),
    ("Counterfeit_v3.0", "SD1.5"),
)


def test_normal_mode_rewrite_is_what_gets_generated(
    client: TestClient, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """AC：普通模式由云端按模型类型的模板改写；改写产物就是真正进工作流的提示词。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    described = "a cat reading a book in a library"
    response = submit(client, mode="normal", prompt=described, model="Anima_base-v1.0")
    assert response.status_code == 202, response.text
    submitted = response.json()

    # 改写结果回给页面只读展示：正向是"前缀 + 模型写的段落"，负向是"基座 + 模型写的排除项"。
    rewritten = submitted["rewritten"]
    assert rewritten is not None
    assert rewritten["positive"].startswith(ANIMA_POSITIVE_PREFIX)
    assert described in rewritten["positive"]
    assert "ugly, bad anatomy" in rewritten["negative"]  # 假模型写的
    assert "realistic" in rewritten["negative"]  # Anima 模板的负向基座（AC）
    # AC：强制负向词对用户不可见——它只出现在送去 ComfyUI 的负向词里。
    assert "guro" not in response.text

    wait_until(lambda: len(fake_comfy.fake.requests) == 1)
    positive, negative = prompt_texts(fake_comfy)
    assert positive == rewritten["positive"]
    assert negative == f"{MANDATORY_NEGATIVES}, {rewritten['negative']}"
    assert negative.startswith(MANDATORY_NEGATIVES)

    # 改写真的由云端完成：模型收到了 system 提示与用户那句描述。
    assert len(fake_llm.fake.requests) == 1
    assert "JSON" in fake_llm.fake.systems()[0]
    assert described in fake_llm.fake.users()[0]


def test_each_model_type_uses_its_own_template(
    client: TestClient, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """AC：四套类型模板生效——选哪个类型的模型，就发哪一套写法给云端。"""

    systems: dict[str, str] = {}
    for model, marker in TYPE_MARKERS:
        fake_comfy.fake.reset(SUCCESS)
        fake_llm.fake.reset()
        response = submit(client, mode="normal", prompt="a quiet lake at dawn", model=model)
        assert response.status_code == 202, (model, response.text)
        system = fake_llm.fake.systems()[0]
        assert marker in system, (model, system)
        systems[marker] = system
        # 写实系（IL / SDXL / SD1.5）不能教模型排掉 realistic：那会把写实模型带歪。
        if marker != "Anima":
            assert "realistic" not in response.json()["rewritten"]["negative"], marker

    assert len(set(systems.values())) == len(TYPE_MARKERS)


def test_advanced_mode_skips_the_rewrite(
    client: TestClient, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """高级模式用户自己写提示词：不调云端、响应里没有改写结果。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    response = submit(client, mode="advanced", prompt="a quiet lake at dawn")
    assert response.status_code == 202
    assert response.json()["rewritten"] is None
    assert fake_llm.fake.requests == []


def test_normal_mode_keeps_the_users_negative_words(
    client: TestClient, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """普通模式也接受 negative：接口说了接受就得用上，不能因为"改写了"就把用户的话丢掉。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    response = submit(
        client, mode="normal", prompt="a cat reading a book", negative_prompt="monochrome"
    )
    assert response.status_code == 202, response.text

    # 用户自己写的排词排在类型模板的负向基座之后、模型改写出来的排词之前（用户的意思优先）。
    negative = response.json()["rewritten"]["negative"]
    assert negative.index("worst quality") < negative.index("monochrome")
    assert negative.index("monochrome") < negative.index(FAKE_NEGATIVE)

    wait_until(lambda: len(fake_comfy.fake.requests) == 1)
    _, workflow_negative = prompt_texts(fake_comfy)
    assert workflow_negative == f"{MANDATORY_NEGATIVES}, {negative}"


# ---- 任务查询也带改写结果：刷新页面不丢（#35） --------------------------------


def test_task_query_carries_the_rewrite_after_submit(
    client: TestClient, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """AC：提交后再查任务（页面刷新 = 重新查一次），改写结果仍然在。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    submitted = submit(client, mode="normal", prompt="a cat reading a book in a library")
    assert submitted.status_code == 202, submitted.text
    submitted_body = submitted.json()
    task_id = submitted_body["task_id"]

    # 提交之后、任务还没跑完时就要查得到：刷新可能发生在任何阶段。
    queried = client.get(f"/api/tasks/{task_id}")
    assert queried.status_code == 200, queried.text
    assert queried.json()["rewritten"] == submitted_body["rewritten"]

    # 任务结束后（演示里刷新通常发生在这时）仍然在：改写结果属于任务，不是一次性响应。
    wait_until(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] == "completed")
    finished = client.get(f"/api/tasks/{task_id}").json()
    assert finished["rewritten"] == submitted_body["rewritten"]
    assert finished["rewritten"]["positive"].startswith(ANIMA_POSITIVE_PREFIX)
    # 同源：查询响应与提交响应给的是同一份，不改写、不重算。
    assert finished["rewritten"]["negative"] == submitted_body["rewritten"]["negative"]


def test_task_query_rewritten_is_null_outside_normal_mode(
    client: TestClient, fake_comfy: FakeComfyServer
) -> None:
    """AC：没有改写结果的任务（高级模式 / 旧任务）返回 `rewritten: null`，仍然是 200。"""

    fake_comfy.fake.reset(SUCCESS)
    submitted = submit(client, mode="advanced", prompt="a quiet lake at dawn")
    assert submitted.status_code == 202, submitted.text
    assert submitted.json()["rewritten"] is None

    queried = client.get(f"/api/tasks/{submitted.json()['task_id']}")
    assert queried.status_code == 200, queried.text
    assert queried.json()["rewritten"] is None


# ---- 与 #8 的先后：队列满的 429 赢过改写的 504 ---------------------------------


def test_a_full_queue_is_rejected_before_the_rewrite_is_attempted(
    settings: Settings, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """满队列时立刻 429，不能先花一次改写、更不能把原因错报成 504（#8 的 AC）。

    这条守的是两张票的边界：改写在入队之前跑，但"队列满"这个结论必须先生效——
    否则改写一挂，用户看到的是 `E_LLM_TIMEOUT`（"云端超时"），真相却是队列满了。
    """

    small = replace(settings, queue_max=2, prompt_timeout_s=0.2)
    fake_comfy.fake.hold()  # 按住 /history：一个在跑、两个在等，队列刚好满
    with TestClient(create_app(small)) as client:
        try:
            running = submit(client, mode="advanced", prompt="a cat reading a book")
            assert running.status_code == 202, running.text
            wait_until(
                lambda: client.get(f"/api/tasks/{running.json()['task_id']}").json()["status"]
                == "generating"
            )
            for prompt in ("queued one", "queued two"):
                queued = submit(client, mode="advanced", prompt=prompt)
                assert queued.status_code == 202, queued.text

            # 改写这条线此刻是坏的（会超时）：若再往前走，拿到的一定是 504。
            fake_llm.fake.reset(TIMEOUT)
            rejected = submit(client, mode="normal", prompt="one more cat")
        finally:
            fake_comfy.fake.release()

    assert rejected.status_code == 429, rejected.text
    assert rejected.json()["error"]["code"] == "E_QUEUE_FULL"
    # 一次改写都没发起：不是"付了钱才发现没位置"。
    assert fake_llm.fake.requests == []


# ---- 改写失败：504 E_LLM_TIMEOUT，绝不退回原文 ---------------------------------


def test_rewrite_timeout_is_e_llm_timeout_and_creates_no_task(
    settings: Settings, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    """AC：改写超时返回 `E_LLM_TIMEOUT`，任务不创建，也不会拿原文去出图。"""

    impatient = replace(settings, prompt_timeout_s=0.2)
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset(TIMEOUT)
    with TestClient(create_app(impatient)) as client:
        response = submit(client, mode="normal", prompt="a quiet lake at dawn")

        assert response.status_code == 504, response.text
        error = response.json()["error"]
        assert error["code"] == "E_LLM_TIMEOUT"
        assert error["detail"]["reason"] == "timeout"
        # 没有任务、没有排队、没有 ComfyUI 调用 = 没有"静默退化成原文"这条路。
        assert client.get("/api/queue").json() == {"waiting": 0, "running": False}

    assert fake_comfy.fake.requests == []


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [(REFUSAL, "rejected"), (GARBAGE, "bad_response")],
    ids=["refusal", "garbage"],
)
def test_rewrite_refusal_is_also_e_llm_timeout(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    scenario: str,
    reason: str,
) -> None:
    """AC：拒答（平台拦截 / 模型回一段人话）同样是改写失败，不能当成"合规"或"用原文"。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset(scenario)
    response = submit(client, mode="normal", prompt="a quiet lake at dawn")

    assert response.status_code == 504, response.text
    assert response.json()["error"]["code"] == "E_LLM_TIMEOUT"
    assert response.json()["error"]["detail"]["reason"] == reason
    assert fake_comfy.fake.requests == []
    assert "rewritten" not in response.json()


def test_normal_mode_without_a_configured_key_is_refused(
    settings: Settings, fake_comfy: FakeComfyServer
) -> None:
    """没配 key = 普通模式不可用。**不退回原文**，高级模式照常可用。"""

    unconfigured = replace(settings, prompt_key=None)
    fake_comfy.fake.reset(SUCCESS)
    with TestClient(create_app(unconfigured)) as client:
        refused = submit(client, mode="normal", prompt="a quiet lake at dawn")
        assert refused.status_code == 504, refused.text
        assert refused.json()["error"]["code"] == "E_LLM_TIMEOUT"
        assert refused.json()["error"]["detail"]["reason"] == "unconfigured"

        advanced = submit(client, mode="advanced", prompt="a quiet lake at dawn")
        assert advanced.status_code == 202, advanced.text
        wait_until(lambda: len(fake_comfy.fake.requests) == 1)

    # 普通模式那次连 ComfyUI 都没碰到。
    assert len(fake_comfy.fake.requests) == 1


# ---- 日志红线：提示词不以明文进日志 -------------------------------------------


def test_logs_carry_fingerprints_but_never_the_prompt_text(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC：日志只记指纹与模板名；用户原文与改写产物都不进日志（AGENTS.md §5）。"""

    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    described = "a cat reading a book in a library"

    with caplog.at_level(logging.INFO, logger="drawrtai"):
        response = submit(client, mode="normal", prompt=described)
        assert response.status_code == 202, response.text
        task_id = response.json()["task_id"]
        wait_until(lambda: len(fake_comfy.fake.requests) == 1)
        wait_until(lambda: len(client.get(f"/api/tasks/{task_id}").json()["images"]) == 1)

    assert f"prompt_fp={prompt_fingerprint(described)}" in caplog.text
    assert "rewrite ok" in caplog.text
    assert "template=anima" in caplog.text
    assert described not in caplog.text  # 原文与改写产物都不许出现
    assert FAKE_NEGATIVE.split(",")[0] not in caplog.text  # 负向词同样不许出现


# ---- 页面：只读展示 -----------------------------------------------------------


def test_landing_page_shows_the_rewrite_read_only(client: TestClient) -> None:
    """AC：改写结果以只读形式展示给用户；前端完全不认识强制负向词。"""

    page = client.get("/")
    assert page.status_code == 200
    html = page.text

    assert "/js/prompt.js" in html
    for element_id in ("rewrite-positive", "rewrite-negative"):
        tag = _element_tag(html, element_id)
        assert "textarea" in tag
        assert "readonly" in tag, tag

    # #35：改写结果从**任务查询**响应里填（提交响应不再单独渲染），提交前清掉上一次的结果。
    assert "renderRewrite(task, rewriteEls)" in html
    assert "renderRewrite(null, rewriteEls)" in html
    assert "renderRewrite(submitted, rewriteEls)" not in html

    script = client.get("/js/prompt.js")
    assert script.status_code == 200
    for text in (html, script.text):
        assert "guro" not in text  # 强制负向词是服务端的事，前端不抄一份
        assert "nsfw, nude" not in text


def test_landing_page_remembers_the_task_across_reloads(client: TestClient) -> None:
    """AC：提交 → 刷新页面 → 改写结果仍然可见。

    页面本来不记任务号，刷新后连任务都查不到；#35 把任务号放进地址栏（`?task=`），
    刷新时按它重新查任务，改写结果随之恢复。
    """

    page = client.get("/")
    assert page.status_code == 200
    html = page.text

    assert "/js/task_link.js" in html
    # B1：整段首屏恢复接线一起断言。只查 `taskIdFromSearch(...)` 会被自愈分支满足——
    # 把「读到任务号 → resumeTask」那几行删掉，用例必须变红。
    compact = re.sub(r"\s+", " ", html)
    assert (
        "const rememberedTaskId = taskIdFromSearch(location.search); "
        "if (rememberedTaskId) { resumeTask(rememberedTaskId); }"
    ) in compact
    # 自愈按稳定错误码判断，不按 HTTP 400（未知任务若改 404，这里不该静默失效）。
    assert "code === 'E_BAD_REQUEST'" in html
    # 清空/写入都必须带 pathname：只传查询串时空字符串会保留旧的 `?task=`，自愈就失效了。
    assert "hrefWithTask(location.pathname, location.search, submitted.task_id)" in html
    assert "hrefWithTask(location.pathname, location.search, null)" in html
    assert "history.replaceState" in html
    # 刷新恢复不能锁住提交按钮：恢复的可能是一张还要排很久的任务。
    assert html.count("submitEl.disabled = true") == 1
    assert html.count("submitEl.disabled = false") == 1

    script = client.get("/js/task_link.js")
    assert script.status_code == 200
    for name in ("taskIdFromSearch", "searchWithTask", "hrefWithTask"):
        assert name in script.text


def _element_tag(html: str, element_id: str) -> str:
    match = re.search(r'<[a-z]+[^>]*id="' + element_id + r'"[^>]*>', html)
    assert match is not None, element_id
    return match.group(0)