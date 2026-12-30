"""运行期配置。

唯一允许出现 ComfyUI 地址的地方是环境变量 `COMFY_BASE_URL`（来自 `.env`）。
本模块**不写死任何主机地址**；没配置时服务仍能启动，健康检查如实报告 `configured=false`。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from app.core.clock import Clock, SystemClock

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "var"
DEFAULT_WORKFLOW_DIR = REPO_ROOT / "assets" / "workflow"
DEFAULT_MODEL_MANIFEST = REPO_ROOT / "docs" / "model.yaml"
# 云端 LLM 的 OpenAI 兼容入口（千问 MaaS）。地址可在 .env 覆盖；密钥永远只从环境读。
# 与 docs/API.yaml 必须一致（tests/test_docs_consistency.py 守着）：两边写不同的 host，
# 按文档配的 key 就会打到另一台服务器，表现为莫名其妙的 401/超时。
DEFAULT_LLM_BASE_URL = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
# 纯文本复核用的默认模型：要快、要便宜，判断力够用即可（docs/API.yaml 的 drawrtAI_review）。
DEFAULT_REVIEW_MODEL = "deepseek-v4.1-flash"
# 提示词改写用的默认模型（docs/API.yaml 的 drawrtAI_prompt）：只写文字，不碰图片。
DEFAULT_PROMPT_MODEL = "deepseek-v4.1-flash"
# RAG 检索用的默认 embedding 模型（#106，ADR-0009 §4 决定 22）。
DEFAULT_EMBEDDING_MODEL = "text-embedding-v4"


def _env_int(source: Mapping[str, str], name: str, default: int) -> int:
    raw = (source.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数，实际是 {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"环境变量 {name} 必须是正整数，实际是 {value}")
    return value


def _env_float(source: Mapping[str, str], name: str, default: float) -> float:
    raw = (source.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是数字，实际是 {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"环境变量 {name} 必须是正数，实际是 {value}")
    return value


def _env_bool(source: Mapping[str, str], name: str, default: bool) -> bool:
    """布尔配置：只认 1/true/yes/on 与 0/false/no/off，其它值启动即报错（#106）。"""

    raw = (source.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"环境变量 {name} 必须是布尔值（1/true/yes/on 或 0/false/no/off），实际是 {raw!r}"
    )


@dataclass(frozen=True, slots=True)
class Settings:
    """一份不可变的运行期配置；测试直接构造它来指向假服务。"""

    comfy_base_url: str | None = None
    # v0.2：MySQL 运行库（ADR-0006）。为空 / 非法时启动即拒绝，不出现"半可用"状态。
    database_url: str | None = None
    # 测试可注入；默认系统时钟。后续会话过期、图片保留期都从这里取 now（#46）。
    clock: Clock = field(default_factory=SystemClock, compare=False, repr=False)
    queue_max: int = 10  # #8 消费：最多允许多少个任务同时排队（正在生成的不算）
    wait_per_image_s: int = 15  # #8 消费：粗估每张图的生成秒数（SDXL 1024/25 步实测 15s）
    # #72：超分任务的估时口径与出图不同（1024→4096 实测约 10s，且一次只有一张）。
    # 不区分任务种类的话，10s 的超分会被当成 15s×N 的出图任务报给排队用户（ADR-0008 后果）。
    wait_per_upscale_s: int = 10
    # ---- v0.2 账号与会话（#47，ADR-0006 §2/§3）----
    # bcrypt cost：生产 12。测试注入 4，否则每个用例一次哈希就要几百毫秒。
    bcrypt_rounds: int = 12
    # 会话有效期固定 7 天（滑动），见 ADR-0006 §3——不开放成环境变量。
    session_cleanup_interval_s: float = 300.0  # 过期会话行的清理间隔
    # ---- 图片保留期与清理（#49，ADR-0006 §5）----
    # 未收藏且未入资产的图从 `created_at` 起固定保留这么多天；数值只出现在 ADR 与配置里。
    image_retention_days: int = 7
    # 每用户资产张数上限（#71，ADR-0007 §2）；超出回 `E_ASSET_FULL`。
    asset_max: int = 200
    # 每用户待审投稿上限与已通过作品上限（#73，ADR-0007 §2）；超出回 `E_SUBMIT_LIMIT`。
    submit_pending_max: int = 5
    submit_approved_max: int = 20
    # 同一资产累计投稿次数（含撤回、含被拒）与每用户保留的已终结历史条数（#84，ADR-0007 §4）；
    # 超次数回 `E_SUBMIT_LIMIT`，超条数由 `SubmissionService` 物理删行。
    submit_attempt_max: int = 10
    submit_history_max: int = 20
    # 过期图的清理线程间隔（启动时必定先清一次）。
    image_cleanup_interval_s: float = 300.0
    data_dir: Path = DEFAULT_DATA_DIR
    workflow_dir: Path = DEFAULT_WORKFLOW_DIR
    model_manifest_path: Path = DEFAULT_MODEL_MANIFEST
    # ComfyUI 的 `--output-directory`（#10）。后端与 ComfyUI 同机时由它清理侧产物；
    # 留空 = 只清 `/history`，输出文件不动（跨机跑后端时的默认行为）。
    comfy_output_dir: Path | None = None
    comfy_request_timeout_s: float = 60.0
    comfy_poll_timeout_s: float = 300.0
    comfy_probe_timeout_s: float = 5.0
    poll_interval_s: float = 0.25
    # ---- L1 文本闸（#6）----
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    review_key: str | None = None  # 空 = 云端复核没启用（不是降级）
    review_model: str = DEFAULT_REVIEW_MODEL
    review_timeout_s: float = 5.0
    # 外部词表：为空则落在 data_dir/moderation/blocklist.txt（ADR-0002 修订决定 2）
    moderation_blocklist_path: Path | None = None
    # ---- 提示词改写（#7）----
    prompt_key: str | None = None  # 空 = 普通模式无法改写（不是"退回原文"）
    prompt_model: str = DEFAULT_PROMPT_MODEL
    prompt_timeout_s: float = 15.0
    # ---- v0.4 RAG 检索（#106，ADR-0009 §4 决定 17、21–23）----
    # embedding 不可用（key 为空 / 超时 / 接口失败）只让检索退化为纯关键词，不阻塞生成。
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    # 空 = 不可用；有效值见 effective_embedding_key()（回退 `DRAWRTAI_PROMPT_KEY`）。
    embedding_key: str | None = None
    # None = 未设；有效值见 effective_embedding_base_url()（回退 `DRAWRTAI_LLM_BASE_URL`）。
    embedding_base_url: str | None = None
    embedding_timeout_s: float = 10.0
    rag_enabled: bool = True
    # None = 未设；有效值见 effective_lancedb_path()（回退到仓库 var/lancedb）。
    lancedb_path: Path | None = None
    # ---- v0.4 MCP 只读服务（#109，ADR-0009 §5 决定 26）----
    # 独立进程，不挂进 FastAPI；默认只监听回环。非回环必须同时设置 token，否则进程拒绝启动。
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765
    mcp_token: str | None = None
    # 进程内令牌桶：默认 60 次/分钟（按 HTTP 请求计），多 worker 会成倍放大限额。
    mcp_rate_per_min: int = 60

    def effective_embedding_key(self) -> str | None:
        """embedding key：显式值优先，否则回退提示词改写的 key。"""

        return self.embedding_key or self.prompt_key

    def effective_embedding_base_url(self) -> str:
        """embedding base URL：显式值优先，否则回退 LLM base URL。"""

        return self.embedding_base_url or self.llm_base_url or DEFAULT_LLM_BASE_URL

    def effective_lancedb_path(self) -> Path:
        """LanceDB 派生缓存目录：显式值优先，否则就是仓库 `var/lancedb`。"""

        return self.lancedb_path or DEFAULT_DATA_DIR / "lancedb"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """从 `.env`（若存在）与环境变量构造配置；显式传入 env 时不读 `.env`。"""

        if env is None:
            load_dotenv(REPO_ROOT / ".env")
            source: Mapping[str, str] = os.environ
        else:
            source = env

        base_url = (source.get("COMFY_BASE_URL") or "").strip().rstrip("/") or None
        database_url = (source.get("DATABASE_URL") or "").strip() or None
        data_dir = (source.get("DRAWRTAI_DATA_DIR") or "").strip()
        manifest = (source.get("DRAWRTAI_MODEL_MANIFEST") or "").strip()
        comfy_output_dir = (source.get("COMFY_OUTPUT_DIR") or "").strip()
        llm_base_url = (source.get("DRAWRTAI_LLM_BASE_URL") or "").strip().rstrip("/")
        blocklist = (source.get("DRAWRTAI_MODERATION_BLOCKLIST") or "").strip()
        review_model = (source.get("DRAWRTAI_REVIEW_MODEL") or "").strip()
        prompt_model = (source.get("DRAWRTAI_PROMPT_MODEL") or "").strip()
        prompt_key = (source.get("DRAWRTAI_PROMPT_KEY") or "").strip() or None
        embedding_model = (source.get("DRAWRTAI_EMBEDDING_MODEL") or "").strip()
        embedding_key = (source.get("DRAWRTAI_EMBEDDING_KEY") or "").strip() or None
        embedding_base_url = (
            (source.get("DRAWRTAI_EMBEDDING_BASE_URL") or "").strip().rstrip("/")
            or None
        )
        lancedb = (source.get("DRAWRTAI_LANCEDB_PATH") or "").strip()
        mcp_host = (source.get("DRAWRTAI_MCP_HOST") or "").strip() or "127.0.0.1"
        mcp_token = (source.get("DRAWRTAI_MCP_TOKEN") or "").strip() or None
        data_dir_path = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        return cls(
            comfy_base_url=base_url,
            database_url=database_url,
            queue_max=_env_int(source, "QUEUE_MAX", 10),
            wait_per_image_s=_env_int(source, "WAIT_PER_IMAGE_S", 15),
            wait_per_upscale_s=_env_int(source, "WAIT_PER_UPSCALE_S", 10),
            bcrypt_rounds=_env_int(source, "DRAWRTAI_BCRYPT_ROUNDS", 12),
            image_retention_days=_env_int(source, "DRAWRTAI_IMAGE_RETENTION_DAYS", 7),
            asset_max=_env_int(source, "ASSET_MAX", 200),
            submit_pending_max=_env_int(source, "SUBMIT_PENDING_MAX", 5),
            submit_approved_max=_env_int(source, "SUBMIT_APPROVED_MAX", 20),
            submit_attempt_max=_env_int(source, "SUBMIT_ATTEMPT_MAX", 10),
            submit_history_max=_env_int(source, "SUBMIT_HISTORY_MAX", 20),
            data_dir=data_dir_path,
            workflow_dir=DEFAULT_WORKFLOW_DIR,
            model_manifest_path=Path(manifest) if manifest else DEFAULT_MODEL_MANIFEST,
            comfy_output_dir=Path(comfy_output_dir) if comfy_output_dir else None,
            llm_base_url=llm_base_url or DEFAULT_LLM_BASE_URL,
            review_key=(source.get("DRAWRTAI_REVIEW_KEY") or "").strip() or None,
            review_model=review_model or DEFAULT_REVIEW_MODEL,
            review_timeout_s=_env_float(source, "DRAWRTAI_REVIEW_TIMEOUT_S", 5.0),
            moderation_blocklist_path=Path(blocklist) if blocklist else None,
            prompt_key=prompt_key,
            prompt_model=prompt_model or DEFAULT_PROMPT_MODEL,
            prompt_timeout_s=_env_float(source, "DRAWRTAI_PROMPT_TIMEOUT_S", 15.0),
            embedding_model=embedding_model or DEFAULT_EMBEDDING_MODEL,
            embedding_key=embedding_key,
            embedding_base_url=embedding_base_url,
            embedding_timeout_s=_env_float(
                source, "DRAWRTAI_EMBEDDING_TIMEOUT_S", 10.0
            ),
            rag_enabled=_env_bool(source, "DRAWRTAI_RAG_ENABLED", True),
            lancedb_path=Path(lancedb) if lancedb else None,
            mcp_host=mcp_host,
            mcp_port=_env_int(source, "DRAWRTAI_MCP_PORT", 8765),
            mcp_token=mcp_token,
            mcp_rate_per_min=_env_int(source, "DRAWRTAI_MCP_RATE_PER_MIN", 60),
        )
