"""模型清单：解析、校验，以及真实清单的形状（#3）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.services.model_catalogue import (
    DEFAULT_MODEL_MANIFEST,
    ManifestError,
    UnknownModelError,
    load_catalogue,
)
from app.services.workflow import WorkflowKind

VALID_MANIFEST = """\
schema: drawrtai.models/1
types:
  - type: Tiny
    prompt_template: anima
    workflow: merge
    resolutions:
      - {width: 512, height: 512}
    models:
      - name: tiny-model
        defaults: {steps: 20, cfg: 7, sampler_name: euler, scheduler: normal, denoise: 1}
        paint_style: anim
"""


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "model.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def test_real_manifest_has_the_four_types_and_six_models() -> None:
    catalogue = load_catalogue(DEFAULT_MODEL_MANIFEST)

    assert [entry.type for entry in catalogue.types] == [
        "Anima",
        "Illustrious (IL)",
        "SDXL (XL)",
        "SD1.5 (SD1)",
    ]
    assert [model.name for entry in catalogue.types for model in entry.models] == [
        "Anima_base-v1.0",
        "WAI-illustrious_v17.0",
        "AnythingXL_XL",
        "JuggernautXL_Ragnarok",
        "Counterfeit_v3.0",
        "MajicMIX-realistic_v7",
    ]


def test_real_manifest_wires_each_type_to_its_own_prompt_template() -> None:
    """#7：四套类型模板各就各位——普通模式改写靠的就是这张映射。"""

    catalogue = load_catalogue(DEFAULT_MODEL_MANIFEST)

    assert [entry.prompt_template for entry in catalogue.types] == [
        "anima",
        "illustrious",
        "sdxl",
        "sd15",
    ]


def test_real_manifest_resolution_whitelists_are_per_type() -> None:
    catalogue = load_catalogue(DEFAULT_MODEL_MANIFEST)

    anima = catalogue.resolve("Anima_base-v1.0")
    assert [(r.width, r.height) for r in anima.resolutions] == [(1024, 1024)]

    sd1 = catalogue.resolve("Counterfeit_v3.0")
    assert [(r.width, r.height) for r in sd1.resolutions] == [
        (512, 512),
        (512, 768),
        (768, 512),
    ]

    xl = catalogue.resolve("JuggernautXL_Ragnarok")
    assert (832, 1216) in [(r.width, r.height) for r in xl.resolutions]

    for entry in catalogue.types:
        for resolution in entry.resolutions:
            assert resolution.width % 8 == 0
            assert resolution.height % 8 == 0


def test_real_manifest_maps_workflow_kinds_and_auxiliary_files() -> None:
    catalogue = load_catalogue(DEFAULT_MODEL_MANIFEST)

    anima = catalogue.resolve("Anima_base-v1.0")
    assert anima.workflow is WorkflowKind.UNET
    assert anima.model.clip == "anima_baseV10_txt"
    assert anima.model.vae == "qwenImage_qwenImageVAE"

    juggernaut = catalogue.resolve("JuggernautXL_Ragnarok")
    assert juggernaut.workflow is WorkflowKind.MERGE
    assert juggernaut.model.defaults.sampler_name == "euler_ancestral"

    counterfeit = catalogue.resolve("Counterfeit_v3.0")
    assert counterfeit.model.defaults.sampler_name == "dpmpp_2m"
    assert counterfeit.model.defaults.scheduler == "karras"

    # 没指定模型时用清单声明的 default_model。
    assert catalogue.resolve(None).name == "Anima_base-v1.0"


def test_unknown_model_is_reported_by_name() -> None:
    catalogue = load_catalogue(DEFAULT_MODEL_MANIFEST)

    with pytest.raises(UnknownModelError) as excinfo:
        catalogue.resolve("not-in-the-manifest")

    assert "not-in-the-manifest" in str(excinfo.value)


def test_manifest_path_can_be_overridden_by_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write(tmp_path, VALID_MANIFEST)
    settings = Settings.from_env({"DRAWRTAI_MODEL_MANIFEST": str(path)})

    assert settings.model_manifest_path == path
    assert load_catalogue(settings.model_manifest_path).resolve(None).name == "tiny-model"


def test_missing_manifest_names_the_missing_path(tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"

    with pytest.raises(ManifestError) as excinfo:
        load_catalogue(missing)

    assert str(missing) in str(excinfo.value)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("schema: drawrtai.models/1\ntypes: []\n", id="empty-types"),
        pytest.param(VALID_MANIFEST.replace("drawrtai.models/1", "drawrtai.models/2"), id="schema"),
        pytest.param(VALID_MANIFEST.replace("workflow: merge", "workflow: spiral"), id="workflow"),
        pytest.param(
            VALID_MANIFEST.replace("workflow: merge", "workflow: unet"), id="unet-no-clip"
        ),
        pytest.param(
            VALID_MANIFEST.replace("{width: 512, height: 512}", "{width: 500, height: 512}"),
            id="unaligned-resolution",
        ),
        pytest.param(
            VALID_MANIFEST.replace("        defaults:", "        # defaults:"), id="defaults"
        ),
        pytest.param(
            VALID_MANIFEST.replace(
                "paint_style: anim", "paint_style: anim\n        colour: red"
            ),
            id="extra-field",
        ),
        pytest.param(
            VALID_MANIFEST.replace("sampler_name: euler", "sampler_name: ddim"),
            id="sampler-not-in-the-curated-list",
        ),
        pytest.param(
            VALID_MANIFEST.replace("scheduler: normal", "scheduler: turbo"),
            id="scheduler-not-in-the-curated-list",
        ),
        pytest.param(
            # #7：类型指向了不存在的改写模板 → 普通模式整条路走不通，启动就该拒绝。
            VALID_MANIFEST.replace("prompt_template: anima", "prompt_template: danbooru-v9"),
            id="unknown-prompt-template",
        ),
        pytest.param(
            VALID_MANIFEST
            + """\
  - type: Copy
    prompt_template: anima
    workflow: merge
    resolutions:
      - {width: 512, height: 512}
    models:
      - name: tiny-model
        defaults: {steps: 20, cfg: 7, sampler_name: euler, scheduler: normal, denoise: 1}
        paint_style: anim
""",
            id="duplicate-model",
        ),
    ],
)
def test_broken_manifest_is_rejected_with_a_readable_error(
    tmp_path: Path, content: str
) -> None:
    path = _write(tmp_path, content)

    with pytest.raises(ManifestError) as excinfo:
        load_catalogue(path)

    assert "model.yaml" in str(excinfo.value)


def test_unparsable_yaml_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, "types: [\n")

    with pytest.raises(ManifestError) as excinfo:
        load_catalogue(path)

    assert "YAML" in str(excinfo.value)


def test_top_level_must_be_a_mapping(tmp_path: Path) -> None:
    path = _write(tmp_path, "- just\n- a list\n")

    with pytest.raises(ManifestError, match="映射"):
        load_catalogue(path)


MANIFEST_WITH_DEFAULT = """\
schema: drawrtai.models/1
default_model: second-model
types:
  - type: Tiny
    prompt_template: anima
    workflow: merge
    resolutions:
      - {width: 512, height: 512}
    models:
      - name: first-model
        defaults: {steps: 20, cfg: 7, sampler_name: euler, scheduler: normal, denoise: 1}
        paint_style: anim
      - name: second-model
        defaults: {steps: 30, cfg: 5, sampler_name: dpmpp_2m, scheduler: karras, denoise: 1}
        paint_style: realistic
"""


def test_default_model_is_explicit_not_positional(tmp_path: Path) -> None:
    """默认模型由清单声明；增删条目或调序不会偷偷换掉默认值。"""

    catalogue = load_catalogue(_write(tmp_path, MANIFEST_WITH_DEFAULT))

    assert catalogue.resolve(None).name == "second-model"


def test_unknown_default_model_is_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID_MANIFEST + "default_model: nope\n")

    with pytest.raises(ManifestError, match="default_model"):
        load_catalogue(path)


def test_model_name_longer_than_the_api_bound_is_rejected(tmp_path: Path) -> None:
    """清单能列出的名字，提交接口必须收得下；两边都按 120 字符卡。"""

    path = _write(tmp_path, VALID_MANIFEST.replace("tiny-model", "m" * 121))

    with pytest.raises(ManifestError, match="model.yaml"):
        load_catalogue(path)