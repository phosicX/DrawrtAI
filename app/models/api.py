"""API 层 pydantic 模型（对外契约的唯一代码表达）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.errors import ErrorCode
from app.models.lexicon import (
    EN_MAX_CHARS,
    RAW_INPUT_MAX_CHARS,
    ZH_MAX_CHARS,
    LexiconCategory,
)

#: 消息类型，与库里的 `ck_message_kind` 同值。**值域只在这里定义一次**：
#: `app/api/serializers.py` 直接导入它，避免"加一个类型要改两处"。
MessageKind = Literal["frozen", "unfrozen", "work_review"]


class GenerateMode(StrEnum):
    """普通模式由云端 LLM 改写提示词；高级模式原样使用用户提示词。"""

    NORMAL = "normal"
    ADVANCED = "advanced"


class TaskStatus(StrEnum):
    """任务状态机：queued → generating → completed / failed / blocked。"""

    QUEUED = "queued"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"


class TaskKind(StrEnum):
    """任务种类（#72）：出图，或对一张已落地的图做 4 倍超分。

    超分走同一个队列、同一个 worker（ADR-0008 决定 5），但**在判定解析之前**就分流：
    超分模板里没有 Nudenet 节点，走生成那条路会被"判定缺失 = 拒绝"误杀（ADR-0002 决定 6）。
    """

    NORMAL = "normal"
    UPSCALE = "upscale"


class GenerateRequest(BaseModel):
    """一次生成请求。任务与批次 1:1：`count` 张图由一次 ComfyUI 调用出完。"""

    model_config = ConfigDict(extra="forbid")

    mode: GenerateMode = Field(default=GenerateMode.NORMAL, description="普通 / 高级模式")
    prompt: str = Field(min_length=1, max_length=2000, description="正向提示词或自然语言描述")
    negative_prompt: str | None = Field(
        default=None, max_length=2000, description="用户负向提示词；强制负向词由服务端追加"
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="模型名（取自 GET /api/models）；为空则用清单里的第一个",
    )
    width: int | None = Field(
        default=None, ge=64, le=1536, description="自定义宽（64–1536）；与 height 同时给或同时空"
    )
    height: int | None = Field(
        default=None, ge=64, le=1536, description="自定义高（64–1536）；与 width 同时给或同时空"
    )
    count: int = Field(default=1, ge=1, le=4, description="图数 N（1–4），一次 batch 出完")
    seed: int | None = Field(
        default=None,
        ge=0,
        le=2**32 - 1,
        description="种子（仅高级模式，0–4294967295）；为空则由服务端随机",
    )
    steps: int | None = Field(
        default=None, ge=1, le=150, description="采样步数（仅高级模式）；为空用模型清单默认值"
    )
    cfg: float | None = Field(
        default=None, ge=0.0, le=30.0, description="CFG（仅高级模式）；为空用模型清单默认值"
    )
    sampler_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="采样器（仅高级模式，取自 GET /api/models 的 samplers）；为空用清单默认值",
    )
    scheduler: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="调度器（仅高级模式，取自 GET /api/models 的 schedulers）；为空用清单默认值",
    )
    denoise: float | None = Field(
        default=None, gt=0.0, le=1.0, description="降噪（仅高级模式）；为空用模型清单默认值"
    )


class ImageInfo(BaseModel):
    """一张可展示的图。命中审核时 `id=null`、`blocked=true`，**不提供下载、也不给原图 URL**。

    `id` 是 `image` 表的主键，也是唯一的取图凭据：`url` / `download_url` 都由它拼出来。
    命中图没有行、没有 id，所以它的展示位只能指向 CENSORED 占位图（AGENTS §6）。
    """

    id: int | None = Field(
        description="图片 id（`image` 表主键）；命中审核的图为 null——没有行，也就没有可取的地址"
    )
    ordinal: int = Field(description="批次内原始序号，从 0 开始；命中图的序号也保留")
    url: str = Field(
        description="展示图 URL（相对路径）；`blocked=true` 时指向 CENSORED 占位图"
    )
    download_url: str | None = Field(
        default=None,
        description="下载图 URL（相对路径，PNG 原件）；`blocked=true` 时为 null",
    )
    blocked: bool = Field(default=False, description="是否被审核拦截")
    upscalable: bool = Field(
        default=False,
        description="能否发起 4 倍超分（#72）：有 id 且是普通生成图；超分产物本身不可再超分",
    )


class ImageCardInfo(BaseModel):
    """历史 / 收藏列表里的一张图（#50）：卡片要用的字段，不含提示词。

    提示词与复用参数属于详情（#52），列表只给"哪张、什么时候、多大、收藏了没"。
    只包含还取得到的图：过期未收藏的行不会出现在历史里（取图会 410）。
    """

    id: int = Field(description="图片 id（`image` 表主键），也是取图 / 收藏 / 删除的凭据")
    url: str = Field(description="展示图 URL（相对路径）")
    download_url: str = Field(description="下载图 URL（相对路径，PNG 原件）")
    created_at: datetime = Field(description="出图时间（naive UTC）")
    favorited: bool = Field(description="是否已收藏；收藏中的图不受保留期限制")
    in_asset: bool = Field(
        default=False,
        description="是否在资产里（§5.1）；入资产的图同样不受保留期限制",
    )
    width: int = Field(description="宽（像素）")
    height: int = Field(description="高（像素）")
    model_name: str = Field(description="出图模型名")
    upscalable: bool = Field(
        default=False,
        description="能否发起 4 倍超分（#72）；超分产物为 false（产物没有超分入口）",
    )


class ImageListResponse(BaseModel):
    """一页历史 / 收藏，最新在前；`next_cursor` 为 `None` 表示没有更多。"""

    images: list[ImageCardInfo] = Field(description="本页图片，按 id 倒序（最新在前）")
    next_cursor: int | None = Field(
        default=None, description="下一页游标（本页最后一张的 id）；为 null 时没有更多"
    )


class AssetInfo(ImageCardInfo):
    """资产列表的一项（§5.1）：卡片字段 + 本次加入资产的时间 + asset 行主键。

    `in_asset` 恒为 `true`；`added_at` 是**本次**加入的时间（移出后重新加入会刷新它）。

    卡片上同时有两套编号，**不能混用**（#96）：

    - `id` 是图片 id（`image` 表主键）：取图 / 下载 / 收藏 / 删除 / 移出资产都用它；
    - `asset_id` 是资产标记 id（`asset` 表主键）：**只有投稿**用它（§5.2 请求体的 `asset_id`）。
      两者在真库里不相等，`PUT /api/assets/{image_id}` 返回的卡片也一样带这两个字段。
    """

    asset_id: int = Field(
        description="资产 id（`asset` 表主键）；投稿（§5.2）的请求体用它，**不是** `id`"
    )
    added_at: datetime = Field(description="本次加入资产的时间（naive UTC）")


class AssetResponse(BaseModel):
    """加入资产（`PUT /api/assets/{image_id}`）的结果：加入之后这一项的卡片字段。"""

    asset: AssetInfo


class AssetListResponse(BaseModel):
    """当前在资产里的图，最新加入在前、不分页（上限由 `ASSET_MAX` 兜底）。"""

    assets: list[AssetInfo]


class ImageDetailInfo(BaseModel):
    """图片详情（#52）：放大图 + 完整生成元数据 + 收藏状态。

    `prompt` / `negative_prompt` 是**用户可见的那一份**（普通模式 = 改写产物，高级模式 = 原文），
    不含服务端强制负向词（ADR-0006 §8）。`model` 是提交时的模型 key（「复用参数」用它回填），
    `model_name` 是展示名；两者当前同值，但语义不同。
    """

    id: int = Field(description="图片 id（`image` 表主键）")
    url: str = Field(description="展示图 URL（相对路径，原尺寸 WEBP）")
    download_url: str = Field(description="下载图 URL（相对路径，PNG 原件）")
    created_at: datetime = Field(description="出图时间（naive UTC）")
    favorited: bool = Field(description="是否已收藏；收藏中的图不受保留期限制")
    in_asset: bool = Field(
        default=False, description="是否在资产里（§5.1）；详情弹窗据此显示「已在资产」"
    )
    width: int = Field(description="宽（像素）")
    height: int = Field(description="高（像素）")
    model: str = Field(description="生成时用的模型 key（取自 GET /api/models 的 name）")
    model_name: str = Field(description="模型展示名")
    prompt: str = Field(description="正向提示词（用户可见的那一份）")
    negative_prompt: str = Field(
        description="负向提示词（用户可见的那一份）；**不含**服务端强制负向词"
    )
    steps: int = Field(description="采样步数")
    cfg: float = Field(description="CFG")
    sampler: str = Field(description="采样器")
    scheduler: str = Field(description="调度器")
    denoise: float = Field(description="降噪")
    seed: int = Field(description="种子（「复用参数」保留原值）")
    mode: Literal["normal", "advanced"] = Field(description="生成时的模式")
    upscalable: bool = Field(
        description="能否发起 4 倍超分（#72）：只有普通生成图可以，超分产物永远不可以"
    )
    upscale_image_id: int | None = Field(
        default=None,
        description="已有的超分产物 id（图片 id）；还没超分过则为 null",
    )


class ImageDetailResponse(BaseModel):
    """单张图片详情；与收藏开关的 `{"image": ...}` 同一层包装。"""

    image: ImageDetailInfo


class UpscaleResponse(BaseModel):
    """一次超分请求的结果（#72，`POST /api/images/{id}/upscale`，202）。

    `task_id` 与 `image_id` 恰好只有一个非空：

    - `task_id` 非空 → 已经排进队列，用既有的 `/api/tasks/{id}` 轮询（`kind=upscale`）；
    - `image_id` 非空 → 这张源图之前就超分过，直接返回已有产物 id，**不重复跑**（ADR-0008 决定 3）。

    `queue_position` / `estimated_wait_s` 与提交出图同源（新任务才有意义，已有产物时为 0）。
    """

    task_id: str | None = Field(default=None, description="新排的超分任务号；返回已有产物时为 null")
    image_id: int | None = Field(
        default=None, description="已有超分产物的图片 id；排了新任务时为 null"
    )
    queue_position: int = Field(default=0, description="前方还有多少个排队中的任务")
    estimated_wait_s: int = Field(default=0, description="预计还要等多少秒（粗略）")


class ImageFavoriteResponse(BaseModel):
    """收藏开关的结果：开关之后这张图的卡片字段。"""

    image: ImageCardInfo


class ErrorInfo(BaseModel):
    """任务级失败原因，错误码与 HTTP 错误体同源。"""

    code: ErrorCode = Field(description="稳定错误码之一（v0.3 共十五个，见 docs/api.md §1）")
    message: str = Field(description="可直接展示给用户的中文文案")


class RewrittenPromptsInfo(BaseModel):
    """普通模式的改写结果，页面只读展示。

    **不含**服务端强制负向词：那七个词是安全底线，用户既看不到也覆盖不掉（#7 的 AC）。
    所以 `negative` 是"发送串去掉前缀"，不是最终发送值——最终值是
    `compose_negative(negative)`（强制负向词拼在最前）。
    """

    positive: str = Field(description="真正送进工作流的正向提示词（已带类型模板的画质前缀）")
    negative: str = Field(
        description=(
            "展示用的负向提示词：类型模板基座 + 用户自己写的 + 改写出来的。"
            "它不含强制负向词——实际发给 ComfyUI 的是 compose_negative(negative)，"
            "即那七个词永远拼在它前面"
        )
    )


class GenerateResponse(BaseModel):
    """提交成功：任务号 + 初始排队位置与预计等待 + 普通模式的改写结果。"""

    task_id: str
    status: TaskStatus
    queue_position: int = Field(description="前方还有多少个排队中的任务（正在生成的不算）")
    estimated_wait_s: int = Field(
        description="预计还要等多少秒（粗略）：排队 = 轮到自己，生成中 = 出图"
    )
    rewritten: RewrittenPromptsInfo | None = Field(
        default=None,
        description="普通模式的改写结果（只读展示）；高级模式为 null（不做改写）",
    )


class TaskResponse(BaseModel):
    """轮询结果：状态、排队位置、预计等待、普通模式的改写结果、图片、失败原因。"""

    task_id: str
    status: TaskStatus
    kind: TaskKind = Field(
        default=TaskKind.NORMAL,
        description="任务种类（#72）：normal = 出图，upscale = 4 倍超分",
    )
    queue_position: int
    estimated_wait_s: int = Field(
        default=0, description="预计还要等多少秒（粗略）；completed / failed / blocked 为 0"
    )
    created_at: datetime
    degraded: bool = Field(default=False, description="外部依赖不可用时的降级标记（L1 用）")
    rewritten: RewrittenPromptsInfo | None = Field(
        default=None,
        description=(
            "与提交响应里的 `rewritten` 是同一个任务字段（同源）；高级模式或没有改写结果时"
            "为 null。页面刷新后靠它恢复只读展示（#35）"
        ),
    )
    images: list[ImageInfo] = Field(default_factory=list)
    error: ErrorInfo | None = None


class QueueResponse(BaseModel):
    """队列概览（某个任务的排队位置与预计等待在 TaskResponse 里，见 docs/api.md §2.1）。"""

    waiting: int = Field(description="排队中的任务数（不含正在生成的那个）")
    running: bool = Field(description="当前是否有任务在生成")


class ComfyHealth(BaseModel):
    """ComfyUI 可达性。地址未配置或不可达时 `status` 仍然是 200。"""

    configured: bool
    reachable: bool
    detail: str | None = None


class ModerationHealth(BaseModel):
    """L1 文本闸的状态：只暴露数量与开关，永远不暴露词条本身（#6）。

    `blocklist_loaded=false` 表示外部词表没填（内置最小集仍在守着）；
    词表存在却解析不出词条时服务直接拒绝启动，所以这里不会出现"词表坏了但还在跑"。

    `extra="forbid"`：路由用 `ModerationHealth(**asdict(gate.describe()))` 摊开 `GateInfo`，
    两边字段名一旦对不上，要当场炸掉而不是被 pydantic 静默丢掉。
    """

    model_config = ConfigDict(extra="forbid")

    builtin_entries: int = Field(description="随代码走的内置规则条数")
    blocklist_entries: int = Field(description="外部词表加载到的条数")
    blocklist_loaded: bool = Field(description="外部词表文件是否存在并成功解析")
    cloud_review_configured: bool = Field(
        description="云端复核是否配了 key（false = 没启用，不是降级）"
    )


class PromptHealth(BaseModel):
    """普通模式改写这一路的状态（#7）。

    `rewrite_configured=false` 时普通模式每次提交都会 `504 E_LLM_TIMEOUT`（`reason=unconfigured`）——
    把这个信号摆在健康检查里，运维不用靠"用户报错"才发现没配 key。
    """

    rewrite_configured: bool = Field(
        description="是否配了改写用的 key（false = 普通模式不可用，高级模式不受影响）"
    )
    model: str = Field(description="改写用的模型名（不是密钥）")


class HealthResponse(BaseModel):
    status: str
    version: str
    comfy: ComfyHealth
    moderation: ModerationHealth
    prompt: PromptHealth


class ErrorCatalogueItem(BaseModel):
    code: ErrorCode
    http_status: int
    message: str


class ErrorCatalogueResponse(BaseModel):
    errors: list[ErrorCatalogueItem]


class ResolutionInfo(BaseModel):
    width: int
    height: int


class ModelDefaultsInfo(BaseModel):
    """提交时覆盖模板残留值的默认采样参数。"""

    steps: int
    cfg: float
    sampler_name: str
    scheduler: str
    denoise: float


class ModelInfo(BaseModel):
    name: str
    paint_style: Literal["anim", "realistic"] = Field(
        description="画风标签：anim / realistic（LLM 改写用）"
    )
    web_url: str | None = Field(default=None, description="模型主页，仅供展示")
    defaults: ModelDefaultsInfo


class UserInfo(BaseModel):
    """当前登录用户的公开字段。**永远不含**密码哈希与会话 token。"""

    id: int
    email: str
    nickname: str = Field(description="展示用昵称；注册时留空则取邮箱 @ 前 50 字")
    role: Literal["user", "admin"] = Field(description="user / admin（与库里的 CHECK 约束同值）")
    status: Literal["active", "frozen"] = Field(description="active / frozen；frozen 只能只读")
    frozen_reason: str | None = Field(
        default=None, description="冻结原因，用户页顶部展示；解冻后清空；正常账号为 null"
    )


class RegisterRequest(BaseModel):
    """注册。密码的字符/字节上限在服务层判（要给出具体的中文提示）。"""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=254, description="登录标识，服务端转小写")
    password: str = Field(min_length=1, max_length=256, description="8–64 字符且 UTF-8 ≤ 72 字节")
    nickname: str | None = Field(
        default=None, max_length=50, description="可空；为空取邮箱 @ 前的部分（最多 50 字）"
    )


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class AuthResponse(BaseModel):
    """登录/注册成功的响应体；会话 token 只在 Set-Cookie 里，不进响应体。"""

    user: UserInfo


class NicknameUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nickname: str = Field(min_length=1, max_length=50)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class AccountDeletion(BaseModel):
    """注销账号：重输密码 + 输入确认词「删除」（ADR-0006 §5）。"""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=256, description="重输当前密码")
    confirmation: str = Field(
        min_length=1, max_length=16, description="确认词，必须原样输入「删除」"
    )


class MessageInfo(BaseModel):
    """一条通知（ADR-0006 §7）：账号冻结 / 解冻，或投稿审批结果（v0.3）。用户不能创建也不能删除。

    `read_at` 非空 = 已读；打开消息页会把**这次看到的消息**按 id 标已读（ADR-0006 §7）。
    `submission_id` / `work_id` 是前端跳转用的列，`body` 不承载 id（ADR-0007 §8）。
    """

    id: int
    kind: MessageKind = Field(
        description="frozen / unfrozen / work_review，与库里的 CHECK 同值"
    )
    body: str = Field(description="消息正文；冻结消息里含管理员填写的原因")
    submission_id: int | None = Field(
        default=None, description="审批结果消息关联的投稿 id；其余消息为 null"
    )
    work_id: int | None = Field(
        default=None, description="审批通过 / 下架后关联的作品 id；被拒绝的投稿为 null"
    )
    created_at: datetime
    read_at: datetime | None = Field(default=None, description="已读时间；未读为 null")


class MessageReadRequest(BaseModel):
    """把"刚看到的那些消息"标已读（#53）：只按 id，不按"当前所有未读"。

    页面在列表读到什么就传什么 id，因此列表之后新到的消息不会被吞掉。
    """

    model_config = ConfigDict(extra="forbid")

    ids: list[int] = Field(
        max_length=1000,
        description=(
            "要标已读的消息 id，最多 1000 个；"
            "不属于当前用户的 id 不生效，已读的 id 是 no-op"
        ),
    )


class MessageListResponse(BaseModel):
    """当前用户的全部消息，最新在前（消息只由账号状态变化产生，数量很少，不分页）。"""

    messages: list[MessageInfo]
    unread: int = Field(description="未读条数，与 GET /api/messages/unread 同源")


class UnreadResponse(BaseModel):
    """未读数。导航角标用它；`POST /api/messages/read` 返回**标完之后剩余**的未读数。

    只有全部标完才是 0；列表之后新到的消息仍会计入。
    """

    unread: int


class AdminUserInfo(BaseModel):
    """管理列表里的一行：**只有账号状态**，没有图片、提示词、密码哈希或会话。

    冻结原因与时间只对 `status=frozen` 有意义，其余时候为 null。
    """

    id: int
    email: str
    nickname: str
    role: Literal["user", "admin"]
    status: Literal["active", "frozen"]
    frozen_reason: str | None = Field(default=None, description="冻结原因；解冻后清空")
    frozen_at: datetime | None = Field(default=None, description="冻结时间；解冻后清空")
    created_at: datetime
    last_login_at: datetime | None = None


class AdminUserResponse(BaseModel):
    user: AdminUserInfo


class AdminUserListResponse(BaseModel):
    users: list[AdminUserInfo]
    total: int = Field(description="全部账号数（与分页无关）")
    page: int
    page_size: int


class FreezeRequest(BaseModel):
    """冻结必须带原因（ADR-0006 §6）：原因会写进 `message` 交给用户看。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=1000,
        description="去掉首尾空白后 1–200 字（上限由服务层判，原始值上限 1000）",
    )


#: 投稿状态，与库里的 `ck_submission_status` 同值（ADR-0007 §4）。
SubmissionStatus = Literal["pending", "approved", "rejected", "withdrawn", "offline"]


class CreateSubmissionRequest(BaseModel):
    """从资产里的**某一张图**投稿（#73）。源图用 `asset_id` 指定，不接受图片 id：

    只有当前在资产里的图才能投（移出的资产不算），这是 ADR-0007 §1 的入口定义。
    标题 / 描述会过 L1 文本闸；`hide_prompt` 表示通过后作品行**不存**正负提示词。

    **两套编号别混**（#96）：`asset_id` 取自 `GET /api/assets` 卡片的 `asset_id`（`asset` 表主键），
    不是卡片的 `id`（图片 id，取图 / 收藏 / 删除 / 移出资产用它）。真库里两者不相等，
    传 `id` 会得到 `404 E_NOT_FOUND`。
    """

    model_config = ConfigDict(extra="forbid")

    asset_id: int = Field(
        gt=0,
        description=(
            "资产 id：`GET /api/assets` 卡片里的 `asset_id`（`asset` 表主键），"
            "不是 `id`（图片 id）"
        ),
    )
    title: str = Field(
        min_length=1, max_length=40, description="作品标题，1–40 字；首尾空白会被去掉"
    )
    description: str | None = Field(
        default=None, max_length=300, description="作品描述，最多 300 字；为空即不写"
    )
    hide_prompt: bool = Field(
        default=False, description="true = 通过后作品行不存正负提示词（快照里也没有）"
    )

    @field_validator("title", "description", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        # 先去掉首尾空白，再走长度约束：40 字标题带空格不该被判成 42 字（docs/api.md §5.2）。
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("description", mode="after")
    @classmethod
    def _empty_description_is_none(cls, value: str | None) -> str | None:
        return value or None


class SubmissionInfo(BaseModel):
    """一条投稿。`url` 是源图的**展示图**地址（`/api/images/<image_id>`）。

    提示词等元数据快照不在这个响应里：那是审批页（#74）与作品详情用的字段，
    我的投稿列表只需要状态、次数与拒绝理由。
    """

    id: int
    asset_id: int
    image_id: int
    url: str = Field(description="源图展示图地址（属主鉴权，/api/images/<id>）")
    title: str
    description: str | None = None
    hide_prompt: bool = Field(description="通过后是否隐藏提示词")
    status: SubmissionStatus
    attempt_no: int = Field(description="该资产第几次投稿；被拒后重投递增")
    text_degraded: bool = Field(
        description="投稿时云端复核不可用（只过了本地闸）；审批页必须标出（ADR-0007 §3）"
    )
    work_id: int | None = Field(default=None, description="通过后指向作品；其余状态为 null")
    created_at: datetime
    reviewed_at: datetime | None = None
    reason: str | None = Field(default=None, description="拒绝 / 强制下架的理由")


class SubmissionResponse(BaseModel):
    submission: SubmissionInfo


class SubmissionListResponse(BaseModel):
    """我的投稿，最新在前；不分页——条数上界由配额与历史清理兜住（`docs/api.md` §5.2）：
    pending ≤5、approved ≤20、每资产 ≤3 条 rejected、最近 `SUBMIT_HISTORY_MAX` 条 withdrawn，
    外加每个资产的最新一行（累计次数靠它计数）。
    """

    submissions: list[SubmissionInfo]


class ReviewSubmissionSummary(BaseModel):
    """待审列表的一行：只放队列卡片要用的字段，**不含提示词与元数据快照**。

    管理员点开某一条才取详情（`GET /api/admin/submissions/{id}`）；列表不承载提示词。
    """

    id: int
    status: SubmissionStatus
    author_nickname: str
    title: str
    attempt_no: int
    text_degraded: bool
    image_url: str | None = Field(
        default=None, description="审阅图 URL；只有 pending 有值"
    )
    created_at: datetime


class ReviewSubmissionInfo(BaseModel):
    """管理员审阅一条投稿：审阅副本 + 标题描述 + **投稿时的**元数据快照（#74）。

    提示词只在作者没有隐藏时才有值；隐藏时库里就是 NULL（ADR-0007 §3），这里不会补出来。
    `image_url` 只在 `pending` 时给出——通过 / 拒绝之后副本已经移走或删除（ADR-0007 §5）。
    """

    id: int
    status: SubmissionStatus
    author_nickname: str = Field(description="作者昵称（快照自投稿人；管理员不能审自己的）")
    title: str
    description: str | None = None
    hide_prompt: bool
    attempt_no: int
    text_degraded: bool = Field(
        description="投稿时云端复核不可用；审批页必须显示这条提示（ADR-0007 §3）"
    )
    image_url: str | None = Field(
        default=None, description="审阅图 URL；只有 pending 有值"
    )
    created_at: datetime
    reviewed_at: datetime | None = None
    reason: str | None = Field(default=None, description="拒绝理由；通过时为空")
    work_id: int | None = Field(default=None, description="通过后生成的作品 id")
    model: str
    model_name: str
    prompt: str | None = Field(default=None, description="正向提示词；隐藏时为空")
    negative_prompt: str | None = Field(default=None, description="负向提示词；隐藏时为空")
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    denoise: float
    seed: int
    width: int
    height: int
    source_created_at: datetime = Field(description="源图的生成时间")


class ReviewSubmissionResponse(BaseModel):
    submission: ReviewSubmissionInfo


class ReviewSubmissionListResponse(BaseModel):
    """待审队列：最早提交的在前；`total` 是当前待审条数。"""

    submissions: list[ReviewSubmissionSummary]
    total: int


class RejectSubmissionRequest(BaseModel):
    """拒绝必须带理由；去首尾空白后 1–200 字（上限由服务层判，原始值上限 1000）。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        min_length=1,
        max_length=1000,
        description="拒绝理由，去掉首尾空白后 1–200 字",
    )


class WorkInfo(BaseModel):
    """作品墙的一条作品（#74 的最简公开面）：列表只给墙要用的字段。

    作品是**快照**：作者、标题、公开副本都不回头引用源图；公开面**没有下载地址**
    （`image_url` 只指向作品自己的副本，ADR-0007 §6）。
    """

    id: int
    title: str
    author_nickname: str = Field(description="作者昵称快照；作者注销后为「已注销」")
    image_url: str = Field(description="作品公开副本（WEBP）；没有下载端点")
    width: int
    height: int
    approved_at: datetime


class WorkListResponse(BaseModel):
    """公开作品列表：通过时间倒序、每页 20 条。"""

    works: list[WorkInfo]
    total: int = Field(description="全部可见作品数（与分页无关）")
    page: int
    page_size: int


class WorkDetailInfo(BaseModel):
    """作品详情（#75）：公开面能看到的全部字段，**没有下载地址**。

    - `image_url` 只指向作品自己的公开副本（与列表同一口径）；
    - `hide_prompt=1` 的作品，`positive_prompt` / `negative_prompt` 都是 `null`：
      作者把参数藏起来之后，公开面与审批面都拿不到（ADR-0007 §6）；
    - `is_owner` 只告诉页面"给不给下架按钮"，不是鉴权：非属主拿到的字段与游客完全一致。
    """

    id: int
    title: str
    description: str | None
    author_nickname: str = Field(description="作者昵称快照；作者注销后为「已注销」")
    hide_prompt: bool = Field(description="作者是否隐藏了生成参数")
    model: str
    model_name: str
    positive_prompt: str | None = Field(description="隐藏提示词时为 null")
    negative_prompt: str | None = Field(description="隐藏提示词时为 null")
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    denoise: float
    seed: int
    width: int
    height: int
    source_created_at: datetime = Field(description="原图的生成时间（快照）")
    approved_at: datetime
    offline_at: datetime | None = Field(
        description="下架时间；公开详情里恒为 null，属主与管理员追溯时才有值"
    )
    offline_reason: str | None = Field(description="管理员强制下架的理由；作者自下架为 null")
    offline_by_nickname: str | None = Field(
        description="下架人昵称快照（#90）；迁移前下架的作品为 null，作品行没下架时为 null"
    )
    is_owner: bool = Field(description="当前请求者是不是作者；不是鉴权")
    image_url: str = Field(description="作品公开副本（WEBP）；没有下载端点")


class WorkDetailResponse(BaseModel):
    """`GET /api/works/{id}`：单件作品的公开详情。"""

    work: WorkDetailInfo


class OfflineWorkRequest(BaseModel):
    """下架作品的请求体（#75）。

    作者自己下架不需要理由（`POST /api/works/{id}/offline` 可以不带 body）；
    管理员强制下架走 `POST /api/admin/works/{id}/offline`，理由去首尾空白后必填、≤200
    （ADR-0007 §5）。
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(
        default="",
        max_length=1000,
        description="强制下架理由：去首尾空白后 1–200 字；作者下架时不用传",
    )


class LexiconTagInfo(BaseModel):
    """一条启用词条（#105）：公开读与管理员写共用同一份字段。"""

    id: str = Field(description="en 派生的稳定 slug；编辑 en 不改 id")
    category: LexiconCategory = Field(description="19 个白名单分类之一")
    en: str = Field(description="英文写法")
    zh: str = Field(description="中文释义")
    aliases_zh: list[str] = Field(description="中文检索别名；只读，不作为可选词条")


class LexiconTagListResponse(BaseModel):
    """`GET /api/lexicon/tags`：全部启用词条 + 当前词库版本。"""

    version: int = Field(description="词库版本；管理员每次成功写入递增")
    tags: list[LexiconTagInfo]


class LexiconTagCreateRequest(BaseModel):
    """管理员新增词条：`id` 由服务端从 `en` 派生；别名不开放编辑（ADR-0009 决定 8）。"""

    model_config = ConfigDict(extra="forbid")

    category: LexiconCategory = Field(description="19 个白名单分类之一")
    en: str = Field(
        min_length=1,
        max_length=RAW_INPUT_MAX_CHARS,
        description=f"英文写法；去首尾空白后 1–{EN_MAX_CHARS} 字，大小写不敏感唯一",
    )
    zh: str = Field(
        min_length=1,
        max_length=RAW_INPUT_MAX_CHARS,
        description=f"中文释义；去首尾空白后 1–{ZH_MAX_CHARS} 字",
    )


class LexiconTagPatchRequest(BaseModel):
    """管理员编辑词条：至少一个字段；不能改 id，也不能改中文别名。"""

    model_config = ConfigDict(extra="forbid")

    category: LexiconCategory | None = Field(default=None, description="改分类")
    en: str | None = Field(
        default=None,
        min_length=1,
        max_length=RAW_INPUT_MAX_CHARS,
        description="改英文写法；id 保持不变",
    )
    zh: str | None = Field(
        default=None,
        min_length=1,
        max_length=RAW_INPUT_MAX_CHARS,
        description="改中文释义",
    )

    @field_validator("category", "en", "zh")
    @classmethod
    def _field_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("字段不能为 null")
        return value

    @model_validator(mode="after")
    def _at_least_one_field(self) -> LexiconTagPatchRequest:
        if self.category is None and self.en is None and self.zh is None:
            raise ValueError("至少提供一个要修改的字段")
        return self


class LexiconTagResponse(BaseModel):
    """管理员新增 / 编辑后的单条词条。"""

    tag: LexiconTagInfo


class ModelTypeInfo(BaseModel):
    """一个模型家族：共享分辨率白名单，内部若干模型。"""

    type: str
    resolutions: list[ResolutionInfo] = Field(description="该类型的分辨率白名单")
    models: list[ModelInfo]


class ModelsResponse(BaseModel):
    """`GET /api/models`：前端据此渲染「类型 → 模型 → 分辨率」三级选择与高级模式枚举。"""

    samplers: list[str] = Field(description="高级模式可选的八个采样器（提交校验同源）")
    schedulers: list[str] = Field(description="高级模式可选的九个调度器（提交校验同源）")
    types: list[ModelTypeInfo]
