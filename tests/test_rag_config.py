"""RAG 配置（#106）：embedding / LanceDB / 开关与 bool 解析。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import DEFAULT_DATA_DIR, DEFAULT_LLM_BASE_URL, Settings


def test_rag_defaults() -> None:
    settings = Settings.from_env({})

    assert settings.embedding_model == "text-embedding-v4"
    assert settings.embedding_key is None
    assert settings.effective_embedding_key() is None
    assert settings.embedding_base_url is None
    assert settings.effective_embedding_base_url() == DEFAULT_LLM_BASE_URL
    assert settings.embedding_timeout_s == 10.0
    assert settings.rag_enabled is True
    assert settings.lancedb_path is None
    assert settings.effective_lancedb_path() == DEFAULT_DATA_DIR / "lancedb"


def test_embedding_key_and_base_url_fall_back_to_the_prompt_llm_config() -> None:
    settings = Settings.from_env(
        {
            "DRAWRTAI_PROMPT_KEY": "prompt-key",
            "DRAWRTAI_LLM_BASE_URL": "https://example.invalid/v1/",
        }
    )

    assert settings.effective_embedding_key() == "prompt-key"
    assert settings.effective_embedding_base_url() == "https://example.invalid/v1"


def test_embedding_config_wins_over_the_fallback() -> None:
    settings = Settings.from_env(
        {
            "DRAWRTAI_PROMPT_KEY": "prompt-key",
            "DRAWRTAI_LLM_BASE_URL": "https://fallback.invalid/v1",
            "DRAWRTAI_EMBEDDING_KEY": "embedding-key",
            "DRAWRTAI_EMBEDDING_BASE_URL": "https://embedding.invalid/v1/",
            "DRAWRTAI_EMBEDDING_MODEL": "qwen3.7-text-embedding-flash",
            "DRAWRTAI_EMBEDDING_TIMEOUT_S": "3.5",
            "DRAWRTAI_LANCEDB_PATH": "tmp/custom-lancedb",
        }
    )

    assert settings.embedding_key == "embedding-key"
    assert settings.embedding_base_url == "https://embedding.invalid/v1"
    assert settings.effective_embedding_key() == "embedding-key"
    assert settings.effective_embedding_base_url() == "https://embedding.invalid/v1"
    assert settings.embedding_model == "qwen3.7-text-embedding-flash"
    assert settings.embedding_timeout_s == 3.5
    assert settings.lancedb_path == Path("tmp/custom-lancedb")
    assert settings.effective_lancedb_path() == Path("tmp/custom-lancedb")


def test_lancedb_default_stays_var_lancedb_when_data_dir_moves() -> None:
    settings = Settings.from_env({"DRAWRTAI_DATA_DIR": "tmp/other-data"})

    assert settings.effective_lancedb_path() == DEFAULT_DATA_DIR / "lancedb"


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "on"])
def test_rag_enabled_accepts_true_spellings(raw: str) -> None:
    assert Settings.from_env({"DRAWRTAI_RAG_ENABLED": raw}).rag_enabled is True


@pytest.mark.parametrize("raw", ["0", "false", "FALSE", "no", "off"])
def test_rag_enabled_accepts_false_spellings(raw: str) -> None:
    assert Settings.from_env({"DRAWRTAI_RAG_ENABLED": raw}).rag_enabled is False


def test_rag_enabled_rejects_illegal_values_at_startup() -> None:
    with pytest.raises(ValueError, match="DRAWRTAI_RAG_ENABLED"):
        Settings.from_env({"DRAWRTAI_RAG_ENABLED": "sometimes"})
