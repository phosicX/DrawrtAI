"""RAG 注入改写（#107）：普通模式改写前检索词条、注入参考上下文，失败降级不阻塞。

这些用例全部走 fake 检索 / fake LLM，不依赖外网与 GPU。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.services.lexicon import LexiconList, LexiconTagItem
from app.services.llm import ChatClient
from app.services.prompt import (
    ANIMA_TEMPLATE,
    LlmRewriter,
    RewriteAnswer,
    build_rewriter,
)
from app.services.rag_service import RagRetrievalService
from tests.fake_comfy import SUCCESS, FakeComfyServer
from tests.fake_llm import FAKE_NEGATIVE, FakeLlmServer
from tests.helpers import make_client, promote_to_admin


class RecordingChat:
    """记录 sent system/user 的假 ChatClient；回答固定为合法 JSON。"""

    def __init__(self, answer: str = '{"positive": "a cat", "negative": "ugly"}') -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    def complete(self, *, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.answer


class FakeRetriever:
    def __init__(
        self, tags: Sequence[LexiconTagItem] = (), *, error: Exception | None = None
    ) -> None:
        self.tags = list(tags)
        self.error = error
        self.queries: list[tuple[str, int]] = []

    def search_tags(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int = 6,
    ) -> list[LexiconTagItem]:
        self.queries.append((query, limit))
        if self.error is not None:
            raise self.error
        return self.tags[:limit]

    # 运行时接线需要的最小生命周期 / 增量通知接口（本替身不带索引）。
    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def schedule_upsert(self, tag_id: str) -> None:
        pass

    def schedule_delete(self, tag_id: str) -> None:
        pass


def _tag(
    tag_id: str,
    en: str,
    zh: str,
    *,
    category: str = "base",
    aliases: Sequence[str] = (),
) -> LexiconTagItem:
    return LexiconTagItem(
        id=tag_id,
        category=category,
        en=en,
        zh=zh,
        aliases_zh=list(aliases),
    )


def test_normal_rewrite_injects_retrieved_tags_and_keeps_the_json_contract() -> None:
    chat = RecordingChat()
    retriever = FakeRetriever(
        [
            _tag("long_hair", "long hair", "长发", category="hair"),
            _tag("silver_hair", "silver hair", "银发", category="hair"),
        ]
    )
    rewriter = LlmRewriter(chat, retriever=retriever)

    answer = rewriter.rewrite(
        "a girl with long silver hair", template=ANIMA_TEMPLATE, paint_style="anim"
    )

    # 输出契约不变：仍是 ({positive, negative})。
    assert answer == RewriteAnswer(positive="a cat", negative="ugly")
    # query = 用户描述 + 画风；top-k = 6。
    assert retriever.queries == [("a girl with long silver hair\nanim", 6)]
    assert len(chat.calls) == 1
    system, user = chat.calls[0]
    assert system == ANIMA_TEMPLATE.system_prompt
    assert "a girl with long silver hair" in user
    for expected in ("long hair", "长发", "silver hair", "银发"):
        assert expected in user
    assert "JSON" in system


def test_zero_hit_user_message_is_byte_for_byte_the_v0_3_1_message() -> None:
    old_chat = RecordingChat()
    LlmRewriter(old_chat).rewrite(
        "a quiet lake at dawn", template=ANIMA_TEMPLATE, paint_style="anim"
    )
    new_chat = RecordingChat()
    LlmRewriter(new_chat, retriever=FakeRetriever()).rewrite(
        "a quiet lake at dawn", template=ANIMA_TEMPLATE, paint_style="anim"
    )

    assert new_chat.calls[0][1] == old_chat.calls[0][1]
    assert new_chat.calls[0][1] == "画面描述：\na quiet lake at dawn\n\n画风要求：anim"


def test_retriever_failure_still_rewrites_without_reference_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = RecordingChat()
    retriever = FakeRetriever(error=RuntimeError("embedding exploded"))
    rewriter = LlmRewriter(chat, retriever=retriever)

    with caplog.at_level(logging.INFO, logger="drawrtai"):
        answer = rewriter.rewrite(
            "a very private secret phrase", template=ANIMA_TEMPLATE, paint_style="anim"
        )

    # 注入失败不抛错、不改输出契约，退回无 RAG 的改写消息继续改写。
    assert answer == RewriteAnswer(positive="a cat", negative="ugly")
    assert len(chat.calls) == 1
    assert (
        chat.calls[0][1]
        == "画面描述：\na very private secret phrase\n\n画风要求：anim"
    )
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "rag inject" in message
        and "degraded=True" in message
        and "top_k=6" in message
        and "hits=0" in message
        and "elapsed_ms=" in message
        for message in messages
    )


def test_injection_log_contains_only_counts_ids_topk_and_timing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    chat = RecordingChat()
    retriever = FakeRetriever(
        [_tag("tag_abc", "Sensitive English Phrase", "私密中文释义")]
    )
    rewriter = LlmRewriter(chat, retriever=retriever)
    caplog.set_level(logging.INFO, logger="drawrtai")

    rewriter.rewrite(
        "very private user query", template=ANIMA_TEMPLATE, paint_style="realistic"
    )

    inject = [
        record.getMessage() for record in caplog.records if "rag inject" in record.getMessage()
    ]
    assert len(inject) == 1
    message = inject[0]
    for expected in ("top_k=6", "hits=1", "ids=['tag_abc']", "elapsed_ms="):
        assert expected in message
    # 是否降级由检索层自己的 rag retrieval 日志记录；注入层成功时不重复断言未降级。
    assert "degraded=" not in message
    for forbidden in (
        "very private user query",
        "Sensitive English Phrase",
        "私密中文释义",
        "realistic",
    ):
        assert forbidden not in message


def test_keyword_fallback_logs_degraded_and_still_injects(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """embedding 不可用 → 检索层退关键词并记 degraded=True；注入仍发生且不误报未降级。"""

    chat = RecordingChat()
    service = RagRetrievalService(
        FixedLexicon([_tag("long_hair", "long hair", "长发", category="hair")]),
        index=None,
        model="offline-eval",
        enabled=True,
    )
    caplog.set_level(logging.INFO, logger="drawrtai")

    LlmRewriter(chat, retriever=service).rewrite(
        "a girl with long hair", template=ANIMA_TEMPLATE, paint_style="anim"
    )

    assert "long hair" in chat.calls[0][1]
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "rag retrieval" in message
        and "degraded=True" in message
        and "reason=embedding_unconfigured" in message
        for message in messages
    )
    assert not any("degraded=False" in message for message in messages)


def test_build_rewriter_does_not_attach_retriever_when_rag_is_disabled(
    settings: Settings, fake_llm: FakeLlmServer
) -> None:
    retriever = FakeRetriever([_tag("long_hair", "long hair", "长发", category="hair")])
    rewriter = build_rewriter(replace(settings, rag_enabled=False), retriever=retriever)

    assert rewriter is not None
    answer = rewriter.rewrite(
        "a quiet lake at dawn", template=ANIMA_TEMPLATE, paint_style="anim"
    )

    assert answer.positive
    assert retriever.queries == []
    # 关闭开关 = v0.3.1 的 user 消息，逐字节一致。
    assert fake_llm.fake.users() == ["画面描述：\na quiet lake at dawn\n\n画风要求：anim"]


def test_build_rewriter_attaches_retriever_when_rag_is_enabled(
    settings: Settings, fake_llm: FakeLlmServer
) -> None:
    retriever = FakeRetriever([_tag("long_hair", "long hair", "长发", category="hair")])
    rewriter = build_rewriter(replace(settings, rag_enabled=True), retriever=retriever)

    assert rewriter is not None
    answer = rewriter.rewrite(
        "a quiet lake at dawn", template=ANIMA_TEMPLATE, paint_style="anim"
    )

    assert answer.positive
    assert retriever.queries == [("a quiet lake at dawn\nanim", 6)]
    assert "long hair" in fake_llm.fake.users()[0]


# ---- HTTP / 运行时接线：普通模式注入、高级模式不检索、L1 仍在最前 ----------------


def _submit(client: TestClient, **payload: Any) -> Any:
    body: dict[str, Any] = {"prompt": "a quiet lake at dawn"}
    body.update(payload)
    return client.post("/api/generate", json=body)


def _rag_settings(settings: Settings) -> Settings:
    return replace(
        settings,
        rag_enabled=True,
        lancedb_path=settings.data_dir / "lancedb",
    )


def test_normal_mode_http_injects_retrieved_tags_into_the_rewrite_request(
    settings: Settings, fake_comfy: FakeComfyServer, fake_llm: FakeLlmServer
) -> None:
    rag = _rag_settings(settings)
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    with make_client(rag) as client:
        promote_to_admin(client)
        created = client.post(
            "/api/lexicon/tags",
            json={"category": "hair", "en": "long hair", "zh": "长发"},
        )
        assert created.status_code == 201, created.text
        tag_id = created.json()["tag"]["id"]

        response = _submit(client, mode="normal", prompt="a girl with long hair")
        assert response.status_code == 202, response.text
        rewritten = response.json()["rewritten"]
        assert rewritten is not None
        assert "long hair" in rewritten["positive"]

    assert tag_id == "long_hair"
    users = fake_llm.fake.users()
    assert len(users) == 1
    assert users[0].startswith("画面描述：\na girl with long hair\n\n画风要求：anim")
    assert "long hair" in users[0]
    assert "长发" in users[0]
    assert "- long hair（长发）" in users[0]


def test_advanced_mode_never_retrieves_or_injects(
    settings: Settings,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rag = _rag_settings(settings)
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    with caplog.at_level(logging.INFO, logger="drawrtai"), make_client(rag) as client:
        response = _submit(client, mode="advanced", prompt="a quiet lake at dawn")
        assert response.status_code == 202, response.text

    assert fake_llm.fake.requests == []
    assert "rag inject" not in caplog.text
    assert "rag retrieval top_k=" not in caplog.text


def test_l1_block_still_wins_before_any_retrieval(
    settings: Settings,
    tmp_path: Path,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    blocklist = tmp_path / "moderation" / "blocklist.txt"
    blocklist.parent.mkdir(parents=True, exist_ok=True)
    blocklist.write_text("sexual\tsyntheticword107\n", encoding="utf-8")
    gated = replace(
        _rag_settings(settings), moderation_blocklist_path=blocklist
    )
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    with caplog.at_level(logging.INFO, logger="drawrtai"), make_client(gated) as client:
        response = _submit(
            client, mode="normal", prompt="please draw syntheticword107"
        )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "E_BLOCKED_TEXT"
    assert fake_llm.fake.requests == []
    assert fake_comfy.fake.requests == []
    assert "rag inject" not in caplog.text
    assert "rag retrieval top_k=" not in caplog.text


def test_rag_disabled_http_uses_the_v0_3_1_rewrite_message(
    client: TestClient,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # `client` fixture 的 settings 关着 DRAWRTAI_RAG_ENABLED（默认 fixture 的 rag_enabled=False）。
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    with caplog.at_level(logging.INFO, logger="drawrtai"):
        response = _submit(
            client, mode="normal", prompt="a quiet lake at dawn", model="Anima_base-v1.0"
        )

    assert response.status_code == 202, response.text
    assert fake_llm.fake.users() == ["画面描述：\na quiet lake at dawn\n\n画风要求：anim"]
    assert "rag inject" not in caplog.text


def test_normal_mode_still_rewrites_when_injection_raises(
    settings: Settings,
    fake_comfy: FakeComfyServer,
    fake_llm: FakeLlmServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "app.services.runtime.build_retrieval_service",
        lambda lexicon, settings: FakeRetriever(
            error=RuntimeError("index corrupt")
        ),
    )
    rag = replace(settings, rag_enabled=True)
    fake_comfy.fake.reset(SUCCESS)
    fake_llm.fake.reset()
    with caplog.at_level(logging.INFO, logger="drawrtai"), make_client(rag) as client:
        response = _submit(client, mode="normal", prompt="a quiet lake at dawn")

    assert response.status_code == 202, response.text
    assert response.json()["rewritten"] is not None
    assert fake_llm.fake.users() == ["画面描述：\na quiet lake at dawn\n\n画风要求：anim"]
    assert "rag inject" in caplog.text
    assert "degraded=True" in caplog.text
    assert "reason=RuntimeError" in caplog.text


# ---- 固定样例离线对比：无 RAG vs 有 RAG（固定 fake 检索 / fake LLM，不做 LLM-as-judge）--

FIXED_TAGS: list[LexiconTagItem] = [
    _tag("long_hair", "long hair", "长发", category="hair"),
    _tag("silver_hair", "silver hair", "银发", category="hair", aliases=("银丝",)),
    _tag("red_dress", "red dress", "红裙", category="clothing"),
    _tag("starry_sky", "starry sky", "星空", category="environment"),
    _tag("moonlight", "moonlight", "月光", category="lighting"),
    _tag("cat", "cat", "猫", category="base"),
]

#: (user description, paint_style) → 期望的检索命中词条 id（top-k = 6，按相关度/id 排序）。
FIXED_SAMPLES: list[tuple[str, str, list[str]]] = [
    ("a girl with long silver hair", "anim", ["silver_hair", "long_hair"]),
    ("a red dress under the starry sky", "anim", ["red_dress", "starry_sky"]),
    ("窗边站着一位银发少女，穿着红裙", "realistic", ["red_dress", "silver_hair"]),
    ("银丝在月光下", "anim", ["moonlight", "silver_hair"]),
    ("a quiet library at dawn", "realistic", []),
]


class FixedLexicon:
    """固定样例词库：不读 DB，只喂给真实 RagRetrievalService 的关键词/混合合并逻辑。"""

    def __init__(self, tags: Sequence[LexiconTagItem]) -> None:
        self._tags = list(tags)

    def list_tags(self) -> LexiconList:
        return LexiconList(tags=list(self._tags), version=1)


@pytest.mark.parametrize(("text", "paint_style", "expected_ids"), FIXED_SAMPLES)
def test_fixed_sample_offline_comparison_without_and_with_rag(
    text: str,
    paint_style: str,
    expected_ids: list[str],
    fake_llm: FakeLlmServer,
) -> None:
    fake_llm.fake.reset()
    service = RagRetrievalService(
        FixedLexicon(FIXED_TAGS), index=None, model="offline-eval", enabled=True
    )
    hits = service.search_tags(f"{text}\n{paint_style}", limit=6)
    assert [tag.id for tag in hits] == expected_ids

    def _rewriter(retriever: RagRetrievalService | None = None) -> LlmRewriter:
        return LlmRewriter(
            ChatClient(
                base_url=fake_llm.base_url,
                key="test-prompt-key",
                model="fake-prompt-model",
                timeout_s=5.0,
            ),
            retriever=retriever,
        )

    # 无 RAG：与 v0.3.1 完全相同的 user 消息。
    without = _rewriter().rewrite(
        text, template=ANIMA_TEMPLATE, paint_style=paint_style
    )
    # 有 RAG：同一套改写 / JSON 契约，user 消息多了参考词条。
    with_rag = _rewriter(service).rewrite(
        text, template=ANIMA_TEMPLATE, paint_style=paint_style
    )

    users = fake_llm.fake.users()
    assert len(users) == 2
    assert users[0] == f"画面描述：\n{text}\n\n画风要求：{paint_style}"
    assert "可参考的词库词条" not in users[0]
    # 两种路径解析出的 JSON 契约形状一致，负向词相同。
    assert without.negative == FAKE_NEGATIVE == with_rag.negative
    assert text in without.positive
    assert text in with_rag.positive
    if expected_ids:
        assert users[1].startswith(users[0])
        for tag in hits:
            assert f"- {tag.en}（{tag.zh}）" in users[1]
        assert "可参考的词库词条" in with_rag.positive
        assert with_rag != without
    else:
        # 无命中 = 无 RAG 的旧消息，逐字节一致。
        assert users[1] == users[0]
        assert with_rag == without
