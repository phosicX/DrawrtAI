"""模型清单（`docs/model.yaml`）：启动时解析一次，之后只读。

清单是**唯一**的模型事实来源：模型名、走哪套工作流模板、专属 CLIP/VAE、
分辨率白名单、默认采样参数、画风标签。新增模型只改 YAML，不改路由与队列代码。

解析失败（文件缺失、YAML 非法、字段不合法、重名）一律抛 `ManifestError`，
由 `Runtime` 转成启动失败——不要带着半份清单跑起来。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core.config import DEFAULT_MODEL_MANIFEST
from app.models.sampling import SAMPLER_SET, SCHEDULER_SET
from app.services.prompt import PromptTemplateError, template_for

SCHEMA_ID = "drawrtai.models/1"
_MAX_REPORTED_ERRORS = 5


class ManifestError(Exception):
    """模型清单不可用：部署配置错误，错误信息要能直接读。"""


class UnknownModelError(Exception):
    """请求里的模型名不在清单里。"""


class WorkflowKind(StrEnum):
    """一个模型类型对应的工作流模板种类。"""

    MERGE = "merge"  # 单一 checkpoint，CLIP/VAE 由 checkpoint 自带
    UNET = "unet"  # checkpoint + 清单里专属的 CLIP / VAE


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    width: int = Field(ge=64, le=1536)
    height: int = Field(ge=64, le=1536)

    @model_validator(mode="after")
    def _aligned_to_latent_grid(self) -> Resolution:
        if self.width % 8 or self.height % 8:
            raise ValueError("分辨率必须是 8 的倍数")
        return self


class SamplerDefaults(BaseModel):
    """提交时覆盖模板里的残留值；保证两次请求不会共用上一张图的参数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    steps: int = Field(ge=1, le=150)
    cfg: float = Field(ge=0.0, le=30.0)
    sampler_name: str = Field(min_length=1)
    scheduler: str = Field(min_length=1)
    denoise: float = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _sampler_is_reachable_from_the_ui(self) -> SamplerDefaults:
        """默认值必须能落到前端下拉框里，否则用户一进页面就选中一个非法值。"""

        if self.sampler_name not in SAMPLER_SET:
            raise ValueError(
                f"未知采样器 {self.sampler_name}"
                f"（可选：{', '.join(sorted(SAMPLER_SET))}）"
            )
        if self.scheduler not in SCHEDULER_SET:
            raise ValueError(
                f"未知调度器 {self.scheduler}"
                f"（可选：{', '.join(sorted(SCHEDULER_SET))}）"
            )
        return self


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=120)
    clip: str | None = None
    vae: str | None = None
    web_url: str | None = None
    defaults: SamplerDefaults
    paint_style: Literal["anim", "realistic"]


class ModelType(BaseModel):
    """一个模型家族：共享工作流种类、分辨率白名单与若干模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(min_length=1)
    workflow: WorkflowKind
    #: 普通模式改写用哪套写法模板（#7）；只能取 `app/services/prompt.py` 里已存在的那几套。
    prompt_template: str = Field(min_length=1)
    resolutions: list[Resolution] = Field(min_length=1)
    models: list[ModelSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _prompt_template_exists(self) -> ModelType:
        """模板名写错 = 普通模式整条路走不通，启动时就该拒绝，而不是等第一次提交。"""

        try:
            template_for(self.prompt_template)
        except PromptTemplateError as exc:
            raise ValueError(str(exc)) from exc
        return self

    @model_validator(mode="after")
    def _unet_models_need_aux_files(self) -> ModelType:
        if self.workflow is WorkflowKind.UNET:
            for model in self.models:
                if not model.clip or not model.vae:
                    raise ValueError(f"UNet 类型的模型 {model.name} 必须提供 clip 与 vae")
        return self


class ModelManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_version: Literal["drawrtai.models/1"] = Field(alias="schema")
    model_directory: str | None = None
    notes: str | None = None
    default_model: str | None = None
    types: list[ModelType] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class ModelChoice:
    """「模型 + 它所属的类型」——提交时需要两者才能决定模板与白名单。"""

    type: ModelType
    model: ModelSpec

    @property
    def name(self) -> str:
        return self.model.name

    @property
    def workflow(self) -> WorkflowKind:
        return self.type.workflow

    @property
    def resolutions(self) -> list[Resolution]:
        return self.type.resolutions

    @property
    def default_resolution(self) -> Resolution:
        return self.type.resolutions[0]


class ModelCatalogue:
    """不可变视图；`resolve(None)` 取清单声明的默认模型（缺省为第一个）。"""

    def __init__(self, types: tuple[ModelType, ...], default_name: str | None = None) -> None:
        self._types = types
        self._by_name = {
            model.name: ModelChoice(type=entry, model=model)
            for entry in types
            for model in entry.models
        }
        self._default = (
            self._by_name[default_name]
            if default_name is not None
            else next(iter(self._by_name.values()))
        )

    @property
    def types(self) -> tuple[ModelType, ...]:
        return self._types

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return tuple(self._by_name.values())

    @property
    def default(self) -> ModelChoice:
        return self._default

    def resolve(self, name: str | None) -> ModelChoice:
        if name is None:
            return self.default
        try:
            return self._by_name[name]
        except KeyError:
            raise UnknownModelError(f"未知模型：{name}") from None


def load_catalogue(path: Path = DEFAULT_MODEL_MANIFEST) -> ModelCatalogue:
    if not path.is_file():
        raise ManifestError(f"找不到模型清单：{path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"读不到模型清单 {path}：{exc}") from exc
    except UnicodeDecodeError as exc:
        raise ManifestError(f"模型清单 {path.name} 不是 UTF-8 编码：{exc}") from exc

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestError(f"模型清单 {path.name} 不是合法 YAML：{exc}") from exc

    if not isinstance(raw, dict):
        raise ManifestError(f"模型清单 {path.name} 顶层必须是映射（含 schema 与 types）")

    try:
        manifest = ModelManifest.model_validate(raw)
    except ValidationError as exc:
        raise ManifestError(_format_validation_error(path, exc)) from exc

    _check_unique_names(path, manifest.types)
    try:
        return ModelCatalogue(tuple(manifest.types), manifest.default_model)
    except KeyError:
        raise ManifestError(
            f"模型清单 {path.name} 的 default_model 不在清单里：{manifest.default_model}"
        ) from None


def _check_unique_names(path: Path, types: list[ModelType]) -> None:
    seen_types: set[str] = set()
    seen_models: set[str] = set()
    for entry in types:
        if entry.type in seen_types:
            raise ManifestError(f"模型清单 {path.name} 里类型名重复：{entry.type}")
        seen_types.add(entry.type)
        for model in entry.models:
            if model.name in seen_models:
                raise ManifestError(f"模型清单 {path.name} 里模型名重复：{model.name}")
            seen_models.add(model.name)


def _format_validation_error(path: Path, exc: ValidationError) -> str:
    errors = exc.errors()
    details = [
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
        for error in errors[:_MAX_REPORTED_ERRORS]
    ]
    remaining = len(errors) - len(details)
    suffix = f"（还有 {remaining} 处）" if remaining > 0 else ""
    return f"模型清单 {path.name} 不合法：{'；'.join(details)}{suffix}"