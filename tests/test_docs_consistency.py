"""「文档 → 代码」抽查（#10 的追加验收）。

#10 的追加验收要求演示前核对至少三处：**错误码表、任务状态机、审核闸门**。错误码表已由
`tests/test_errors.py` 守住；这里补另外两处，外加这次改到的 LLM 端点与清理契约——文档漂移
会让 CI 直接红，不用等到演示现场才发现。

原则：每一条都从文档原文取值，再和代码里的**唯一来源**比；不读实现细节、不复制双方定义。
"""

from __future__ import annotations

import re

import yaml

from app.core.config import (
    DEFAULT_LLM_BASE_URL,
    DEFAULT_PROMPT_MODEL,
    DEFAULT_REVIEW_MODEL,
    REPO_ROOT,
)
from app.models.api import TaskStatus
from app.services.review import REVIEW_CLASS, VERDICT_SCHEMA

DOCS = REPO_ROOT / "docs"


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def test_api_yaml_matches_the_llm_endpoint_in_config() -> None:
    """按 docs/API.yaml 配 key 必须打到代码的默认 host，否则会 401/超时到别处。"""

    config = yaml.safe_load(_read("docs/API.yaml"))
    entries = {item["name"]: item for item in config["api"]}

    prompt = entries["drawrtAI_prompt"]
    review = entries["drawrtAI_review"]
    assert prompt["base_url"] == DEFAULT_LLM_BASE_URL
    assert review["base_url"] == DEFAULT_LLM_BASE_URL
    assert prompt["model"] == DEFAULT_PROMPT_MODEL
    assert review["model"] == DEFAULT_REVIEW_MODEL


def test_task_state_machine_in_the_contract_matches_the_enum() -> None:
    """§2 的状态机图就是 `TaskStatus`；两边多一个/少一个都算契约漂移。"""

    doc = _read("docs/api.md")
    section = doc.split("## 2. 任务状态机", 1)[1].split("### 2.1", 1)[0]
    documented = set(re.findall(r"\b(queued|generating|completed|failed|blocked)\b", section))

    assert documented == {status.value for status in TaskStatus}


def test_review_gate_docs_match_the_l2_parser() -> None:
    """审核闸门：L2 的节点类名与 verdict schema 只能有一份，文档里写的必须是代码认的。"""

    doc = _read("docs/api.md")
    assert VERDICT_SCHEMA in doc
    assert REVIEW_CLASS in doc
    assert "fail-closed" in doc
    assert "ADR-0002" in doc

    glossary = _read("GLOSSARY.md")
    for gate in ("L1 文本闸", "L2 图像闸", "L3 灰区复核"):
        assert gate in glossary, gate


def test_cleanup_contract_is_documented_where_the_code_says_it_is() -> None:
    doc = _read("docs/api.md")
    assert "## 4.1 任务结束后的 ComfyUI 侧清理" in doc
    assert "COMFY_OUTPUT_DIR" in doc
    assert "best-effort" in doc
    assert (DOCS / "adr" / "0005-comfy-artifact-cleanup.md").is_file()
    # 环境变量模板必须能让新机器照着配，而不是只在源码里出现。
    assert "COMFY_OUTPUT_DIR" in _read(".env.example")


def test_agents_script_list_points_at_files_that_exist() -> None:
    agents = _read("AGENTS.md")
    for script in ("bootstrap.ps1", "whoami.ps1", "warmup.py", "demo.ps1"):
        assert script in agents, script
        assert (REPO_ROOT / "scripts" / script).is_file(), script
    # 旧文档里的 start-comfy.ps1 从来不存在；别让下一个人照着它找脚本。
    assert "start-comfy.ps1" not in agents


def _code_block(relative: str, anchor: str) -> str:
    """取文档里某个锚点之后的第一个代码块；用来逐项核对目录清单。"""

    section = _read(relative).split(anchor, 1)[1]
    return section.split("```", 2)[1]


def test_directory_lists_cover_every_service_module() -> None:
    """AGENTS §5 与 README 的目录清单必须覆盖 app/services 下的每个模块。

    漏一个文件，下一个人就会以为"这里没有现成实现"，重复发明一次；新加的模块
    （本票的 artifacts / warmup）正是这么被漏掉的。
    """

    modules = {
        path.stem
        for path in (REPO_ROOT / "app" / "services").glob("*.py")
        if path.stem != "__init__"
    }
    assert modules, "app/services 下没有模块？路径错了"

    blocks = {
        "AGENTS.md": _code_block(
            "AGENTS.md", "v0.1 目标结构（由 T1 / #11 建立，之后所有 ticket 遵守）："
        ),
        "README.md": _code_block("README.md", "## 目录结构"),
    }
    for relative, block in blocks.items():
        missing = sorted(module for module in modules if module not in block)
        assert missing == [], f"{relative} 的目录清单漏了：{missing}"


def test_readme_starts_the_fake_service_by_module_name() -> None:
    """`python tests/fake_comfy.py` 在 editable install 下起不来（`tests` 包不在 sys.path）。"""

    readme = _read("README.md")
    assert "-m tests.fake_comfy" in readme
    assert r"tests\fake_comfy.py" not in readme


def test_glossary_mentions_warmup_and_smoke() -> None:
    glossary = _read("GLOSSARY.md")
    assert "预热（warmup）" in glossary
    assert "冒烟（smoke）" in glossary