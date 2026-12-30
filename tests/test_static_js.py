"""页面模块的契约测试：用 node 真跑 `static/js/*.js`，而不是 grep 源码（#20）。

`test_landing_page_wires_the_result_renderer`（tests/test_e2e_fake.py）只能断言页面接线，
所以「把所有图的 src 覆盖成占位图」这种回归（#14 的失效形态）它是绿的。这里把渲染逻辑
放进可导入的模块，由 node 配一个假 document 真执行一遍，再断言**产出的 src**。

同一套做法覆盖每个可测模块：`results.js`（图片卡片，转义与占位图）、`queue.js`
（排队文案与终态判定，#8）、`form.js`（高级模式提交体与本地校验，#5）、
`prompt.js`（普通模式的改写结果只读展示，#7）、`task_link.js`（刷新后按任务号恢复，#35）
与 v0.2 的 `auth.js`（邮箱/密码/昵称的本地口径）、`nav.js`（导航项与未读角标）、
`api.js`（错误体映射，#47）、`admin.js`（管理页行渲染，#51）、`format.js`（时间显示）、
`gallery.js`（历史/收藏的卡片、空态与「加载更多」，含连点翻页，#50）、
`detail.js`（详情弹窗、元数据与「复用参数」，#52）
与 `messages.js`（消息列表、未读角标，#53）、`asset.js`（资产的入口判定、文案与标记同步，#71）
与 `upscale.js`（超分入口与两句文案，#72）、`submission.js`（投稿状态 / 配额文案 / 卡片，#73）。
与 `works.js`（作品墙卡片与空态，#74）、`review.js`（待审队列、审阅详情与拒绝理由，#74）。
页面里内联的同类代码只能被 grep，改坏了测试不会红。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
RESULTS_JS = STATIC_DIR / "js" / "results.js"
QUEUE_JS = STATIC_DIR / "js" / "queue.js"
FORM_JS = STATIC_DIR / "js" / "form.js"
PROMPT_JS = STATIC_DIR / "js" / "prompt.js"
TASK_LINK_JS = STATIC_DIR / "js" / "task_link.js"
API_JS = STATIC_DIR / "js" / "api.js"
AUTH_JS = STATIC_DIR / "js" / "auth.js"
NAV_JS = STATIC_DIR / "js" / "nav.js"
ADMIN_JS = STATIC_DIR / "js" / "admin.js"
GALLERY_JS = STATIC_DIR / "js" / "gallery.js"
DETAIL_JS = STATIC_DIR / "js" / "detail.js"
MESSAGES_JS = STATIC_DIR / "js" / "messages.js"
ASSET_JS = STATIC_DIR / "js" / "asset.js"
FORMAT_JS = STATIC_DIR / "js" / "format.js"
UPSCALE_JS = STATIC_DIR / "js" / "upscale.js"
SUBMISSION_JS = STATIC_DIR / "js" / "submission.js"
WORKS_JS = STATIC_DIR / "js" / "works.js"
WORK_DETAIL_JS = STATIC_DIR / "js" / "work-detail.js"
REVIEW_JS = STATIC_DIR / "js" / "review.js"
LEXICON_JS = STATIC_DIR / "js" / "lexicon.js"
INDEX_HTML = STATIC_DIR / "index.html"
HOME_HTML = STATIC_DIR / "home.html"
SPACE_HTML = STATIC_DIR / "space.html"
GALLERY_HTML = STATIC_DIR / "gallery.html"
ADMIN_HTML = STATIC_DIR / "admin.html"
LEXICON_HTML = STATIC_DIR / "lexicon.html"
NODE = shutil.which("node")
SITE_NAV_LABELS = ["首页", "文生图", "画廊", "词库", "用户空间", "后台"]
SITE_NAV_HREFS = [
    "/",
    "/index.html",
    "/gallery.html",
    "/lexicon.html",
    "/space.html",
    "/admin.html",
]

# 只有真正要执行 JS 的用例依赖 node；页面接线那条用纯 Python 断言，不该被一起跳过。
requires_node = pytest.mark.skipif(
    NODE is None, reason="需要 node 才能执行页面渲染逻辑；本机没装 node 时跳过（#20）"
)

HARNESS = """
const [, , resultsUrl, taskJson, failFlag] = process.argv;
const { renderImages } = await import(resultsUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    hidden: false,
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = {
  createElement: (tag) => makeNode(tag),
  createTextNode: (text) => ({ text }),
};

const container = makeNode('div');
renderImages(JSON.parse(taskJson), container, doc);

function collect() {
  return container.children.map((figure) => {
    const img = figure.children.find((child) => child.tag === 'img');
    const notice = figure.children.find((child) => child.tag === 'p');
    const caption = figure.children.find((child) => child.tag === 'figcaption');
    const link = caption.children.find((child) => child.tag === 'a');
    const captionText = [caption.textContent, ...caption.children.map((child) => child.text ?? '')]
      .join('');
    return {
      src: img.src ?? null,
      alt: img.alt ?? null,
      caption: captionText,
      href: link ? link.href ?? null : null,
      imgHidden: img.hidden === true,
      notice: notice ? notice.textContent : null,
      noticeHidden: notice ? notice.hidden !== false : null,
      linkHidden: link ? link.hidden === true : null,
    };
  });
}

if (failFlag === 'fail') {
  // 浏览器加载 <img> 失败时会派发 error（410 的 JSON 也走这条路），这里手动触发。
  container.children.forEach((figure) => {
    const img = figure.children.find((child) => child.tag === 'img');
    (img.listeners.error || []).forEach((fn) => fn());
  });
}

process.stdout.write(JSON.stringify(collect()));
"""


def _run_harness(harness: str, module: Path, tmp_path: Path, *args: str) -> Any:
    """把 `harness` 当 ESM 跑起来：模块 URL 与 `args` 依次作为 argv 传入，返回它输出的 JSON。"""

    harness_path = tmp_path / f"{module.stem}-harness.mjs"
    harness_path.write_text(harness, encoding="utf-8")
    completed = subprocess.run(
        [NODE or "node", str(harness_path), module.as_uri(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _render(
    task: dict[str, Any], tmp_path: Path, *, fail: bool = False
) -> list[dict[str, Any]]:
    if not RESULTS_JS.is_file():
        pytest.fail(f"页面渲染逻辑应当在可测模块里：缺少 {RESULTS_JS}（#20）")
    cards: list[dict[str, Any]] = _run_harness(
        HARNESS, RESULTS_JS, tmp_path, json.dumps(task), "fail" if fail else "ok"
    )
    return cards


def _task(*images: dict[str, Any]) -> dict[str, Any]:
    return {"task_id": "abc123", "status": "blocked", "queue_position": 0, "images": list(images)}


def _image(
    ordinal: int,
    image_id: int | None,
    *,
    blocked: bool = False,
    upscalable: bool = True,
) -> dict[str, Any]:
    """#48 的批次里，每张图要么按 id 取，要么走 CENSORED 占位图（没有 id、没有下载）。"""

    if blocked:
        return {
            "id": None,
            "ordinal": ordinal,
            "url": "/censored.jpg",
            "download_url": None,
            "blocked": True,
            "upscalable": False,
        }
    url = f"/api/images/{image_id}"
    return {
        "id": image_id,
        "ordinal": ordinal,
        "url": url,
        "download_url": f"{url}/download",
        "blocked": False,
        # #72：服务端按 kind 算好的判据；超分产物是 false（产物没有超分入口）。
        "upscalable": upscalable,
    }


@requires_node
def test_blocked_image_renders_the_placeholder(tmp_path: Path) -> None:
    """命中图渲染成占位图、没有下载链接、带 CENSORED 提示（#14）。"""

    cards = _render(
        _task(
            {
                "id": None,
                "ordinal": 0,
                "url": "/censored.jpg",
                "download_url": None,
                "blocked": True,
            }
        ),
        tmp_path,
    )

    assert len(cards) == 1
    assert cards[0]["src"] == "/censored.jpg"
    assert cards[0]["href"] is None
    assert "CENSORED" in cards[0]["alt"]
    assert "拦截" in cards[0]["caption"]


@requires_node
def test_clean_image_renders_the_url_the_api_returned(tmp_path: Path) -> None:
    """未命中的图必须原样用 API 给的 url，页面不许自己拼取图地址。"""

    cards = _render(
        _task(
            {
                "id": 42,
                "ordinal": 2,
                "url": "/api/images/42",
                "download_url": "/api/images/42/download",
                "blocked": False,
            }
        ),
        tmp_path,
    )

    assert len(cards) == 1
    assert cards[0]["src"] == "/api/images/42"
    assert cards[0]["href"] == "/api/images/42/download"
    assert "CENSORED" not in cards[0]["alt"]
    assert "第 3 张" in cards[0]["caption"]
    assert cards[0]["noticeHidden"] is True  # 正常图不显示"已过期"
    assert cards[0]["imgHidden"] is False


@requires_node
def test_failed_image_load_shows_a_notice_instead_of_a_broken_image(
    tmp_path: Path,
) -> None:
    """#4：TTL 到期后展示图端点返回 410，<img> 只会变成一个坏图标——换成一句明确的话。"""

    cards = _render(
        _task(
            {
                "id": 7,
                "ordinal": 0,
                "url": "/api/images/7",
                "download_url": "/api/images/7/download",
                "blocked": False,
            }
        ),
        tmp_path,
        fail=True,
    )

    assert cards[0]["imgHidden"] is True
    assert cards[0]["noticeHidden"] is False
    assert "过期" in (cards[0]["notice"] or "")
    assert cards[0]["linkHidden"] is True  # 下载链接同样取不到，别留一个会 410 的入口


@requires_node
def test_mixed_batch_keeps_each_image_on_its_own_url(tmp_path: Path) -> None:
    """同批次逐张渲染（1–4 张）：干净图与占位图各走各的 src，不许被整批覆盖。"""

    cards = _render(
        _task(
            _image(0, 11),
            _image(1, None, blocked=True),
            _image(2, 13),
            _image(3, None, blocked=True),
        ),
        tmp_path,
    )

    assert [card["src"] for card in cards] == [
        "/api/images/11",
        "/censored.jpg",
        "/api/images/13",
        "/censored.jpg",
    ]
    # 命中位没有下载入口，干净位保留各自的下载地址（AC：未命中的正常可下载）。
    assert [card["href"] for card in cards] == [
        "/api/images/11/download",
        None,
        "/api/images/13/download",
        None,
    ]
    assert [card["caption"].split(" · ")[0] for card in cards] == [
        "第 1 张",
        "已拦截",
        "第 3 张",
        "已拦截",
    ]


@requires_node
def test_result_page_renders_by_ordinal_even_if_the_api_returns_them_shuffled(
    tmp_path: Path,
) -> None:
    """#48：按 (ordinal, id) 全序渲染——命中图没有 id，但它的序号仍然占位。"""

    cards = _render(
        _task(_image(3, 30), _image(1, None, blocked=True), _image(0, 10), _image(2, 20)),
        tmp_path,
    )

    assert [card["src"] for card in cards] == [
        "/api/images/10",
        "/censored.jpg",
        "/api/images/20",
        "/api/images/30",
    ]
    assert [card["caption"].split(" · ")[0] for card in cards] == [
        "第 1 张",
        "已拦截",
        "第 3 张",
        "第 4 张",
    ]


def test_index_html_uses_the_renderer_module() -> None:
    """页面必须引用这个模块，而不是把渲染逻辑再内联回去（否则上面的用例就白测了）。"""

    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "/js/results.js" in html
    assert "img.src" not in html


def test_index_html_has_the_advanced_panel_and_uses_the_form_module() -> None:
    """#5：高级面板的每个输入都有一个 id，提交体由可测的 form.js 生成。"""

    html = INDEX_HTML.read_text(encoding="utf-8")

    assert 'id="advanced-panel"' in html
    assert "/js/form.js" in html
    for field in (
        "mode",
        "negative-prompt",
        "seed",
        "steps",
        "cfg",
        "sampler",
        "scheduler",
        "denoise",
        "custom-size",
        "custom-width",
        "custom-height",
    ):
        assert f'id="{field}"' in html, field
    # 高级面板默认收起：普通模式不该先吓用户一跳。
    assert 'id="advanced-panel" hidden' in html


FORM_HARNESS = """
const [, , moduleUrl, casesJson] = process.argv;
const { buildGeneratePayload } = await import(moduleUrl);
const cases = JSON.parse(casesJson);
process.stdout.write(JSON.stringify(cases.map((values) => buildGeneratePayload(values))));
"""


def _payload(values: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    if not FORM_JS.is_file():
        pytest.fail(f"提交体应当由可测模块生成：缺少 {FORM_JS}（#5）")
    parsed: list[dict[str, Any]] = _run_harness(
        FORM_HARNESS, FORM_JS, tmp_path, json.dumps([values])
    )
    return parsed[0]


@requires_node
def test_normal_mode_payload_never_carries_sampling_fields(tmp_path: Path) -> None:
    """普通模式即使页面上残留了采样值，提交体也只带 mode/prompt/model/count/宽高/负向词。"""

    result = _payload(
        {
            "mode": "normal",
            "prompt": "a cat reading a book in a library",
            "count": "3",
            "model": "Anima_base-v1.0",
            "resolution": "1024x1024",
            "negativePrompt": "lowres",
            "seed": "42",
            "steps": "12",
            "cfg": "4.5",
            "denoise": "0.7",
            "samplerName": "dpmpp_2m",
            "scheduler": "karras",
        },
        tmp_path,
    )

    assert result == {
        "payload": {
            "mode": "normal",
            "prompt": "a cat reading a book in a library",
            "count": 3,
            "model": "Anima_base-v1.0",
            "width": 1024,
            "height": 1024,
            "negative_prompt": "lowres",
        }
    }


@requires_node
def test_advanced_payload_carries_every_override_and_keeps_seed_zero(
    tmp_path: Path,
) -> None:
    """AC：手填的种子、步数、CFG、采样器、调度器、降噪与自定义尺寸都进提交体；0 是合法种子。"""

    result = _payload(
        {
            "mode": "advanced",
            "prompt": "a cat reading a book in a library",
            "count": "2",
            "model": "Anima_base-v1.0",
            "resolution": "1024x1024",
            "customSize": True,
            "customWidth": "768",
            "customHeight": "1024",
            "negativePrompt": "  lowres, blurry  ",
            "seed": "0",
            "steps": "12",
            "cfg": "4.5",
            "denoise": "0.75",
            "samplerName": "dpmpp_2m",
            "scheduler": "karras",
        },
        tmp_path,
    )

    assert result["payload"] == {
        "mode": "advanced",
        "prompt": "a cat reading a book in a library",
        "count": 2,
        "model": "Anima_base-v1.0",
        "width": 768,
        "height": 1024,
        "negative_prompt": "lowres, blurry",
        "seed": 0,
        "steps": 12,
        "cfg": 4.5,
        "denoise": 0.75,
        "sampler_name": "dpmpp_2m",
        "scheduler": "karras",
    }


@requires_node
def test_blank_optional_fields_are_omitted_so_the_manifest_defaults_win(
    tmp_path: Path,
) -> None:
    """留空 = 不带该字段，后端据此回落到模型清单默认值。"""

    result = _payload(
        {
            "mode": "advanced",
            "prompt": "a cat",
            "resolution": "512x768",
            "seed": "",
            "steps": "",
            "cfg": "",
            "denoise": "",
            "samplerName": "",
            "scheduler": "",
        },
        tmp_path,
    )

    assert result == {
        "payload": {
            "mode": "advanced",
            "prompt": "a cat",
            "count": 1,
            "width": 512,
            "height": 768,
        }
    }
    assert "seed" not in result["payload"]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        pytest.param({"customWidth": "1004", "customHeight": "1024"}, "8 的倍数", id="grid"),
        pytest.param({"count": "0"}, "1–4", id="count-zero"),
        pytest.param({"count": "5"}, "1–4", id="count-large"),
        pytest.param({"count": "2.5"}, "1–4", id="count-fraction"),
        pytest.param({"customWidth": "1544", "customHeight": "1024"}, "64–1536", id="too-wide"),
        pytest.param({"customWidth": "56", "customHeight": "1024"}, "64–1536", id="too-narrow"),
        pytest.param({"customWidth": "768.5", "customHeight": "1024"}, "整数", id="fraction"),
        pytest.param({"seed": "-1"}, "非负整数", id="seed-negative"),
        pytest.param({"seed": "4294967296"}, "4294967295", id="seed-too-large"),
        pytest.param({"steps": "0"}, "步数不能小于 1", id="steps-small"),
        pytest.param({"steps": "151"}, "步数不能大于 150", id="steps-large"),
        pytest.param({"steps": "12.5"}, "步数必须是整数", id="steps-fraction"),
        pytest.param({"cfg": "30.1"}, "CFG不能大于 30", id="cfg-large"),
        pytest.param({"denoise": "0"}, "降噪必须大于 0", id="denoise-zero"),
        pytest.param({"denoise": "1.5"}, "降噪不能大于 1", id="denoise-large"),
    ],
)
@requires_node
def test_invalid_advanced_values_are_blocked_in_the_page(
    values: dict[str, Any], message: str, tmp_path: Path
) -> None:
    """AC：非法输入在提交时被挡住；前端先拦一遍，用户不必等一次 400。"""

    base: dict[str, Any] = {
        "mode": "advanced",
        "prompt": "a cat",
        "resolution": "1024x1024",
        "customSize": True,
        "customWidth": "768",
        "customHeight": "1024",
    }
    base.update(values)

    result = _payload(base, tmp_path)

    assert "error" in result, result
    assert message in result["error"]


@requires_node
def test_missing_prompt_is_reported_instead_of_submitting(tmp_path: Path) -> None:
    result = _payload({"mode": "advanced", "prompt": "   ", "resolution": "1024x1024"}, tmp_path)

    assert result == {"error": "请先填写提示词"}


@requires_node
def test_advanced_without_custom_size_uses_the_selected_resolution(tmp_path: Path) -> None:
    """没勾自定义分辨率时，宽高来自下拉框（高级模式也不要求白名单）。"""

    result = _payload(
        {"mode": "advanced", "prompt": "a cat", "resolution": "768x1024"},
        tmp_path,
    )

    assert result["payload"]["width"] == 768
    assert result["payload"]["height"] == 1024


QUEUE_HARNESS = """
const [, , moduleUrl, tasksJson] = process.argv;
const { formatTaskStatus } = await import(moduleUrl);
process.stdout.write(JSON.stringify(JSON.parse(tasksJson).map(formatTaskStatus)));
"""


def _status_lines(tasks: list[dict[str, Any]], tmp_path: Path) -> list[str]:
    if not QUEUE_JS.is_file():
        pytest.fail(f"排队文案应当在可测模块里：缺少 {QUEUE_JS}（#8）")
    parsed = _run_harness(QUEUE_HARNESS, QUEUE_JS, tmp_path, json.dumps(tasks))
    lines: list[str] = parsed
    return lines


@requires_node
def test_queued_task_shows_position_and_estimated_seconds(tmp_path: Path) -> None:
    """AC：页面显示「前方 N 个任务（约 M 秒）」。"""

    lines = _status_lines(
        [
            {
                "task_id": "abc123",
                "status": "queued",
                "queue_position": 3,
                "estimated_wait_s": 45,
            }
        ],
        tmp_path,
    )

    assert lines == ["任务 abc123：queued（前方 3 个任务，约 45 秒）"]


@requires_node
def test_generating_task_shows_the_remaining_seconds(tmp_path: Path) -> None:
    lines = _status_lines(
        [
            {
                "task_id": "abc123",
                "status": "generating",
                "queue_position": 0,
                "estimated_wait_s": 12,
            }
        ],
        tmp_path,
    )

    assert lines == ["任务 abc123：generating（前方 0 个任务，约 12 秒）"]


@requires_node
def test_generating_task_past_its_estimate_does_not_say_zero_seconds(
    tmp_path: Path,
) -> None:
    """估算被跑穿时服务端给 0；页面不能报"约 0 秒"（会被读成"立刻就好"）。"""

    lines = _status_lines(
        [
            {
                "task_id": "abc123",
                "status": "generating",
                "queue_position": 0,
                "estimated_wait_s": 0,
            }
        ],
        tmp_path,
    )

    assert lines == ["任务 abc123：generating（前方 0 个任务）"]


@requires_node
def test_finished_task_has_no_queue_hint(tmp_path: Path) -> None:
    lines = _status_lines(
        [
            {
                "task_id": "abc123",
                "status": "completed",
                "queue_position": 0,
                "estimated_wait_s": 0,
            }
        ],
        tmp_path,
    )

    assert lines == ["任务 abc123：completed"]


@requires_node
def test_queued_task_behind_an_overrun_does_not_say_zero_seconds(
    tmp_path: Path,
) -> None:
    """前一张跑穿时，排队的队首也会拿到 0：同样不许报"约 0 秒"（交叉审 blocker 1）。"""

    lines = _status_lines(
        [
            {
                "task_id": "abc123",
                "status": "queued",
                "queue_position": 0,
                "estimated_wait_s": 0,
            }
        ],
        tmp_path,
    )

    assert lines == ["任务 abc123：queued（前方 0 个任务）"]


@requires_node
def test_old_response_without_the_estimate_still_shows_the_position(
    tmp_path: Path,
) -> None:
    """服务端还没升级时页面不能崩，也不能显示 `undefined`。"""

    lines = _status_lines(
        [{"task_id": "abc123", "status": "queued", "queue_position": 2}], tmp_path
    )

    assert lines == ["任务 abc123：queued（前方 2 个任务）"]
    assert "undefined" not in lines[0]


QUEUE_TERMINAL_HARNESS = """
const [, , moduleUrl] = process.argv;
const { isTerminal } = await import(moduleUrl);
const statuses = ['queued', 'generating', 'completed', 'failed', 'blocked'];
process.stdout.write(JSON.stringify(statuses.map(isTerminal)));
"""


@requires_node
def test_terminal_split_is_shared_between_page_loop_and_status_line(
    tmp_path: Path,
) -> None:
    """页面轮询的"可以停了"与文案的"不再报排队"必须是同一个判定（别再各写一遍）。"""

    terminal: list[bool] = _run_harness(
        QUEUE_TERMINAL_HARNESS, QUEUE_JS, tmp_path
    )
    assert terminal == [False, False, True, True, True]


PROMPT_HARNESS = """
const [, , moduleUrl, taskJson] = process.argv;
const { renderRewrite } = await import(moduleUrl);

function field() {
  return { value: '', hidden: true };
}

const els = {
  panel: { hidden: true },
  positive: field(),
  negative: field(),
  negativeRow: { hidden: true },
};

const view = renderRewrite(JSON.parse(taskJson), els);
process.stdout.write(JSON.stringify({
  panelHidden: els.panel.hidden === true,
  positive: els.positive.value,
  negative: els.negative.value,
  negativeRowHidden: els.negativeRow.hidden === true,
  view: view,
}));
"""


def _rewrite(task: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    if not PROMPT_JS.is_file():
        pytest.fail("改写结果的展示逻辑应当在可测模块 static/js/prompt.js 里（#7）")
    return _run_harness(PROMPT_HARNESS, PROMPT_JS, tmp_path, json.dumps(task))


@requires_node
def test_rewrite_result_is_filled_into_read_only_fields(tmp_path: Path) -> None:
    """AC：改写结果以只读形式展示——正向必填，负向有内容才占一行。"""

    rendered = _rewrite(
        {
            "task_id": "abc123",
            "rewritten": {
                "positive": "masterpiece, best quality, score_9, 1girl, library",
                "negative": "worst quality, low quality, realistic",
            },
        },
        tmp_path,
    )

    assert rendered["panelHidden"] is False
    assert rendered["positive"].startswith("masterpiece, best quality, score_9")
    assert rendered["negative"] == "worst quality, low quality, realistic"
    assert rendered["negativeRowHidden"] is False
    assert rendered["view"]["hasNegative"] is True


@requires_node
def test_advanced_mode_and_old_servers_hide_the_rewrite_block(tmp_path: Path) -> None:
    """高级模式（`rewritten: null`）与还没升级的服务端都不能让页面崩或显示 undefined。"""

    advanced = _rewrite({"task_id": "abc123", "rewritten": None}, tmp_path)
    assert advanced["panelHidden"] is True
    assert advanced["positive"] == ""
    assert advanced["view"] is None

    old_server = _rewrite({"task_id": "abc123"}, tmp_path)
    assert old_server["panelHidden"] is True
    assert "undefined" not in json.dumps(old_server)

    # 服务端给了空正向 = 没有可展示的改写结果，不显示半个空框。
    blank = _rewrite({"rewritten": {"positive": "   ", "negative": "x"}}, tmp_path)
    assert blank["panelHidden"] is True


TASK_LINK_HARNESS = """
const [, , moduleUrl, casesJson] = process.argv;
const { hrefWithTask, searchWithTask, taskIdFromSearch } = await import(moduleUrl);
const cases = JSON.parse(casesJson);
process.stdout.write(JSON.stringify(cases.map((item) => {
  if (item.kind === 'parse') {
    return taskIdFromSearch(item.search);
  }
  if (item.kind === 'href') {
    return hrefWithTask(item.pathname, item.search, item.taskId);
  }
  return searchWithTask(item.search, item.taskId);
})));
"""


def _task_link(cases: list[dict[str, Any]], tmp_path: Path) -> list[Any]:
    if not TASK_LINK_JS.is_file():
        pytest.fail("刷新后恢复任务号的逻辑应当在可测模块 static/js/task_link.js 里（#35）")
    return _run_harness(TASK_LINK_HARNESS, TASK_LINK_JS, tmp_path, json.dumps(cases))


@requires_node
def test_task_id_round_trips_through_the_url(tmp_path: Path) -> None:
    """#35：任务号写进 `?task=`，刷新时读回来；旧任务号能被清掉，别的参数不受影响。"""

    results = _task_link(
        [
            {"kind": "parse", "search": "?task=abc123"},
            {"kind": "parse", "search": "?task=%20"},
            {"kind": "parse", "search": "?other=1"},
            {"kind": "store", "search": "?task=old", "taskId": "new"},
            {"kind": "store", "search": "?task=old", "taskId": None},
            {"kind": "store", "search": "?other=1", "taskId": "abc123"},
            # 清空必须给 `replaceState` 一个带 pathname 的地址：空字符串会保留当前查询串。
            {"kind": "href", "pathname": "/", "search": "?task=old", "taskId": None},
            {
                "kind": "href",
                "pathname": "/",
                "search": "?other=1",
                "taskId": "abc123",
            },
            {
                "kind": "href",
                "pathname": "/index.html",
                "search": "?task=old",
                "taskId": "new",
            },
        ],
        tmp_path,
    )

    assert results == [
        "abc123",
        None,
        None,
        "?task=new",
        "",
        "?other=1&task=abc123",
        "/",
        "/?other=1&task=abc123",
        "/index.html?task=new",
    ]


AUTH_HARNESS = """
const [, , moduleUrl] = process.argv;
const { emailProblem, passwordProblem, nicknameProblem } = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  email: [
    emailProblem(''),
    emailProblem('no-at-sign'),
    emailProblem('a@b.c'),
    emailProblem('x'.repeat(255) + '@a.b'),
  ],
  password: [
    passwordProblem('short'),
    passwordProblem('x'.repeat(8)),
    passwordProblem('x'.repeat(64)),
    passwordProblem('x'.repeat(65)),
    passwordProblem('密'.repeat(24)),
    passwordProblem('密'.repeat(25)),
  ],
  nickname: [nicknameProblem(''), nicknameProblem('  '), nicknameProblem('x'.repeat(51))],
}));
"""


@requires_node
def test_auth_js_uses_the_same_password_rules_as_the_backend(tmp_path: Path) -> None:
    """#47：密码 8–64 字符且 UTF-8 ≤ 72 字节（bcrypt 上限）；页面先拦一次，不静默截断。"""

    if not AUTH_JS.is_file():
        pytest.fail("账号表单的校验逻辑应当在可测模块 static/js/auth.js 里（#47）")

    rendered = _run_harness(AUTH_HARNESS, AUTH_JS, tmp_path)
    email = rendered["email"]
    assert email[0] != ""
    assert email[1] != ""
    assert email[2] == ""
    assert email[3] != ""

    password = rendered["password"]
    assert password[0] != ""
    assert password[1] == ""
    assert password[2] == ""
    assert password[3] != ""
    assert password[4] == ""  # 24 个汉字正好 72 字节，是上限内的最后一个合法值
    assert password[5] != ""  # 25 个汉字 = 75 字节，必须被拦住而不是截断
    assert [item != "" for item in rendered["nickname"]] == [True, True, True]


DELETE_ACCOUNT_HARNESS = """
const [, , apiUrl, authUrl] = process.argv;
const api = await import(apiUrl);
const auth = await import(authUrl);
process.stdout.write(JSON.stringify({
  hasDeleteAccount: typeof api.deleteAccount === 'function',
  word: auth.DELETE_CONFIRMATION,
  problems: [
    auth.deleteConfirmationProblem(''),
    auth.deleteConfirmationProblem('   '),
    auth.deleteConfirmationProblem('删'),
    auth.deleteConfirmationProblem('删除账号'),
    auth.deleteConfirmationProblem('删除'),
    auth.deleteConfirmationProblem('  删除  '),
  ],
}));
"""


@requires_node
def test_delete_account_is_exported_and_requires_the_confirmation_word(
    tmp_path: Path,
) -> None:
    """#96：`api.js` 真的导出 `deleteAccount`（页面曾报"没有这个导出"），确认词与后端同口径。

    导入这一步在 node 里真跑一遍：ESM 的具名导出不存在时，`space.html` 整页脚本都会挂掉，
    grep 源码抓不到这种错误。
    """

    if not API_JS.is_file() or not AUTH_JS.is_file():
        pytest.fail("注销的 HTTP 封装与确认词校验应当在 static/js/api.js 与 auth.js 里（#96）")

    rendered = _run_harness(DELETE_ACCOUNT_HARNESS, API_JS, tmp_path, AUTH_JS.as_uri())

    assert rendered["hasDeleteAccount"] is True
    assert rendered["word"] == "删除"
    empty, blank, partial, extra, exact, padded = rendered["problems"]
    # 空值与写错各给一句话（都是非空），不与密码错误混在一起。
    assert empty != "" and blank != ""
    assert partial != "" and extra != ""
    # 与后端一致：去掉首尾空白后严格等于「删除」才放行。
    assert exact == ""
    assert padded == ""


NAV_HARNESS = """
const [, , moduleUrl] = process.argv;
const { navItems } = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  guest: navItems(null),
  user: navItems({ nickname: '小明', email: 'a@b.c', status: 'active' }),
  frozen: navItems({ nickname: '小明', email: 'a@b.c', status: 'frozen' }),
}));
"""


@requires_node
def test_nav_shows_login_for_guests_and_space_for_signed_in_users(tmp_path: Path) -> None:
    """#47：游客看到登录入口；登录后看到昵称、用户空间与登出；冻结账号标出来。"""

    if not NAV_JS.is_file():
        pytest.fail("导航条应当在可测模块 static/js/nav.js 里（#47）")

    rendered = _run_harness(NAV_HARNESS, NAV_JS, tmp_path)
    guest = rendered["guest"]
    assert [item["kind"] for item in guest] == [
        "link", "link", "link", "link", "link", "button",
    ]
    assert [item["label"] for item in guest][-1] == "登录 / 注册"
    assert guest[-1]["action"] == "login"

    user = rendered["user"]
    assert [item["kind"] for item in user] == [
        "link", "link", "link", "link", "link", "text", "button",
    ]
    assert [item["label"] for item in user[:5]] == SITE_NAV_LABELS[:5]
    assert user[5]["label"] == "你好，小明"
    assert user[6]["action"] == "logout"

    labels = [item["label"] for item in rendered["frozen"]]
    assert any("冻结" in label for label in labels)


NAV_BADGE_HARNESS = """
const [, , moduleUrl] = process.argv;
const { navItems, renderNav } = await import(moduleUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    title: '',
    href: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
const space = navItems({ nickname: '小明', email: 'a@b.c', status: 'active' }, 3)
  .find((item) => item.href === '/space.html');
renderNav(container, {
  user: { nickname: '小明', email: 'a@b.c', status: 'active' },
  unread: 312,
  onLogin() {},
  onLogout() {},
}, doc);

const spaceLink = container.children.find(
  (child) => child.tag === 'a' && child.href === '/space.html'
);
const badge = spaceLink.children.find((child) => child.className === 'nav-badge');

process.stdout.write(JSON.stringify({
  itemBadge: space ? space.badge : null,
  zero: navItems({ nickname: '小明', email: 'a@b.c', status: 'active' }, 0)
    .find((item) => item.href === '/space.html').badge ?? null,
  guest: navItems(null, 5),
  linkLabel: spaceLink.textContent,
  badgeText: badge ? badge.textContent : null,
  badgeClass: badge ? badge.className : null,
  badgeTitle: badge ? badge.title : null,
}));
"""


@requires_node
def test_nav_shows_the_unread_badge_and_caps_it(tmp_path: Path) -> None:
    """#53：导航上的未读数；0 条不显示；超过 99 显示 99+；游客看不到角标。"""

    if not NAV_JS.is_file():
        pytest.fail("导航条应当在可测模块 static/js/nav.js 里（#47）")

    rendered = _run_harness(NAV_BADGE_HARNESS, NAV_JS, tmp_path)
    assert rendered["itemBadge"] == "3"
    assert rendered["zero"] is None
    # 游客也看到站点导航（#70 的四项），但没有未读角标，登录入口仍在。
    assert any(item["kind"] == "button" and item["action"] == "login" for item in rendered["guest"])
    assert [item.get("badge") for item in rendered["guest"]] == [None] * len(rendered["guest"])
    assert rendered["linkLabel"] == "用户空间"
    assert rendered["badgeText"] == "99+"
    assert rendered["badgeClass"] == "nav-badge"
    assert "未读消息" in rendered["badgeTitle"]


MESSAGES_HARNESS = """
const [, , moduleUrl, payloadJson] = process.argv;
const { messageKindLabel, renderMessageList } = await import(moduleUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const payload = JSON.parse(payloadJson);
const list = makeNode('ul');
renderMessageList(list, payload.messages, doc);
const empty = makeNode('ul');
renderMessageList(empty, [], doc);

process.stdout.write(JSON.stringify({
  labels: [
    messageKindLabel('frozen'),
    messageKindLabel('unfrozen'),
    messageKindLabel('something-else'),
  ],
  items: list.children.map((item) => {
    const head = item.children[0];
    const kind = head.children[0];
    const time = head.children[1];
    const body = item.children[1];
    return {
      kind: kind.textContent,
      time: time.textContent,
      body: body.textContent,
      headClass: head.className,
      bodyClass: body.className,
    };
  }),
  empty: empty.children.map((item) => item.textContent),
}));
"""


@requires_node
def test_messages_module_renders_kind_time_and_body(tmp_path: Path) -> None:
    """#53：消息行显示「为什么」与时间；空态不显示 undefined。"""

    if not MESSAGES_JS.is_file():
        pytest.fail("消息的展示逻辑应当在可测模块 static/js/messages.js 里（#53）")

    rendered = _run_harness(
        MESSAGES_HARNESS,
        MESSAGES_JS,
        tmp_path,
        json.dumps(
            {
                "messages": [
                    {
                        "id": 2,
                        "kind": "unfrozen",
                        "body": "你的账号已解冻，可以继续生成。",
                        "created_at": "2026-12-10T09:05:00",
                        "read_at": None,
                    },
                    {
                        "id": 1,
                        "kind": "frozen",
                        "body": "你的账号已被冻结：发布违规内容",
                        "created_at": "2026-12-09T01:02:03",
                        "read_at": None,
                    },
                ]
            }
        ),
    )

    local = datetime.fromisoformat("2026-12-10T09:05:00+00:00").astimezone()
    assert rendered["labels"] == ["账号被冻结", "账号已解冻", "账号通知"]
    assert [item["kind"] for item in rendered["items"]] == ["账号已解冻", "账号被冻结"]
    assert rendered["items"][0]["body"] == "你的账号已解冻，可以继续生成。"
    assert rendered["items"][0]["time"] == " · " + local.strftime("%Y-%m-%d %H:%M")
    assert rendered["items"][0]["headClass"] == "message-head"
    assert rendered["items"][0]["bodyClass"] == "message-body"
    assert rendered["empty"] == ["还没有消息。"]
    assert "undefined" not in json.dumps(rendered)


def test_index_page_shows_the_unread_badge() -> None:
    """#53：文生图页导航也要显示未读数，而不是只有用户页显示。"""

    text = INDEX_HTML.read_text(encoding="utf-8")
    assert "unreadForNav" in text
    assert "unread: unread" in text


def test_admin_page_nav_also_uses_the_shared_badge() -> None:
    """导航条是三个页面共享的（ADR-0006 §9）：管理页同样取未读数。"""

    text = ADMIN_HTML.read_text(encoding="utf-8")
    assert "unreadForNav" in text
    assert "unread: unread" in text


API_HARNESS = """
const [, , moduleUrl] = process.argv;
const { ApiError } = await import(moduleUrl);
const err = new ApiError('E_AUTH_REQUIRED', '请先登录', 401);
process.stdout.write(JSON.stringify({
  name: err.name,
  code: err.code,
  message: err.message,
  status: err.status,
  instanceofError: err instanceof Error,
}));
"""


@requires_node
def test_api_js_exposes_the_stable_error_code(tmp_path: Path) -> None:
    """#47：页面按 `err.code` 分支（401 → 弹登录框），不解析文案。"""

    if not API_JS.is_file():
        pytest.fail("账号相关的 HTTP 封装应当在可测模块 static/js/api.js 里（#47）")

    rendered = _run_harness(API_HARNESS, API_JS, tmp_path)
    assert rendered == {
        "name": "ApiError",
        "code": "E_AUTH_REQUIRED",
        "message": "请先登录",
        "status": 401,
        "instanceofError": True,
    }


def test_space_page_has_the_five_tabs_and_the_delete_account_entry() -> None:
    """#47 的落点（2）+ #71 的资产页签 + #96 的注销入口：用户空间五格齐、账号面板完整。

    #47 当时故意不放注销按钮（留给生命周期票），#49 只落了 API；#96 补上 UI 入口。
    """

    assert SPACE_HTML.is_file(), "用户空间页面 static/space.html 应当在 #47 建出来"
    text = SPACE_HTML.read_text(encoding="utf-8")
    for tab in ("history", "favorites", "assets", "messages", "account"):
        assert f'id="tab-{tab}"' in text
        assert f'id="panel-{tab}"' in text
    # #96：注销入口 = 当前密码 + 确认词 + 危险按钮（`btn--danger`），走 api.js 的 deleteAccount。
    for element in (
        'id="delete-account-form"',
        'id="delete-password"',
        'id="delete-confirmation"',
        'id="delete-account-confirm"',
        'id="delete-account-msg"',
    ):
        assert element in text, element
    assert "btn btn--danger" in text
    assert "deleteAccount" in text
    assert "deleteConfirmationProblem" in text
    # 提交前必须二次确认，且确认文案说的是"注销"而不是顺手复用删除图片的那一句。
    assert "window.confirm('注销后账号、图片与消息都会一起消失" in text
    assert "不影响注销" in text
    # 冻结账号也能注销（ADR-0006 §6）：入口不按状态禁用——表单里不许出现 disabled，
    # 提交处理也不许按 account.status / frozen 提前 return（那会让冻结用户永远删不掉账号）。
    form = text.split('id="delete-account-form"', 1)[1].split("</form>", 1)[0]
    assert "disabled" not in form
    handler = text.split("// 注销（#96）", 1)[1].split("refresh();", 1)[0]
    assert "account.status" not in handler
    assert "frozen" not in handler
    # 与文生图页同一条红线：页面不构造 img.src，也不引用图片端点（#47 不碰图片归属）。
    assert "img.src" not in text
    assert "/images/" not in text


def test_space_assets_panel_lists_removes_and_opens_detail() -> None:
    """#71 AC：资产面板 = 列表 + 移出 + 跳详情；标记同步与空态走可测模块。"""

    text = SPACE_HTML.read_text(encoding="utf-8")
    for element in ("assets-gallery", "assets-status"):
        assert f'id="{element}"' in text, element
    assert "/js/asset.js" in text
    for symbol in ("listAssets", "addAsset", "removeAsset"):
        assert symbol in text, symbol
    assert "onRemoveAsset" in text
    assert "assetEmptyMessage" in text
    # 面板里不放「加载更多」：资产只有一页（上限 ASSET_MAX）。
    assert 'id="assets-more"' not in text


def test_space_messages_panel_uses_the_message_module_and_cannot_delete() -> None:
    """#53：消息面板由可测模块渲染；打开面板即标已读；没有删除 / 清空入口。"""

    text = SPACE_HTML.read_text(encoding="utf-8")
    assert 'id="message-list"' in text
    assert "/js/messages.js" in text
    assert "markMessagesRead" in text
    assert "listMessages" in text
    assert "unreadForNav" in text

    panel = text.split('id="panel-messages"', 1)[1].split("</section>", 1)[0]
    assert "不能手动删除" in panel
    assert "账号删除时会一起消失" in panel
    assert "清空" not in panel
    assert "<button" not in panel


def test_index_page_wires_the_login_dialog_and_gated_submit() -> None:
    """文生图页：导航条、登录/注册框、未登录时拦截提交并在登录后重放（#47）。"""

    text = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="site-nav"' in text
    assert 'id="auth-dialog"' in text
    for field in ("login-email", "login-password", "register-email", "register-password"):
        assert f'id="{field}"' in text
    assert "pendingSubmit" in text
    assert "refreshNav()" in text


def test_login_and_register_forms_stack_labels_above_their_inputs() -> None:
    """#122：登录 / 注册卡片竖排，标签紧邻对应输入框；输入框不能在列方向被拉高。"""

    text = INDEX_HTML.read_text(encoding="utf-8")
    forms = (
        (
            "login-form",
            (("login-email", "login-email"), ("login-password", "login-password")),
        ),
        (
            "register-form",
            (
                ("register-email", "register-email"),
                ("register-password", "register-password"),
                ("register-nickname", "register-nickname"),
            ),
        ),
    )
    for form_id, fields in forms:
        assert f'<form id="{form_id}" class="form form--stack">' in text
        form = text.split(f'<form id="{form_id}"', 1)[1].split("</form>", 1)[0]
        for label_id, input_id in fields:
            assert re.search(
                rf'<label for="{label_id}">[^<]+</label>\s*<input id="{input_id}"',
                form,
            ), (form_id, label_id)

    stacked_inputs = [
        declarations
        for selector, declarations in _css_rules()
        if ".form--stack" in selector and "input" in selector
    ]
    assert any(
        "flex: 0 0 auto" in declarations
        for declarations in stacked_inputs
    )


@pytest.mark.parametrize(
    ("page", "dialog_id"),
    ((INDEX_HTML, "auth-dialog"), (LEXICON_HTML, "lexicon-dialog")),
)
def test_wide_dialogs_share_one_component_modifier(page: Path, dialog_id: str) -> None:
    """#122：登录 / 注册与词条编辑对话框共用宽弹窗修饰符，不各页重复宽度规则。"""

    text = page.read_text(encoding="utf-8")
    assert f'<dialog id="{dialog_id}" class="dialog dialog--wide">' in text
    wide_rules = [
        declarations
        for selector, declarations in _css_rules()
        if selector == ".dialog--wide"
    ]
    assert wide_rules
    assert any(
        "width: min(38rem, 92vw)" in declarations
        and "max-width: 92vw" in declarations
        for declarations in wide_rules
    )


ADMIN_HARNESS = """
const [, , moduleUrl, formatUrl] = process.argv;
const { freezeReasonProblem, canModerate, renderUserRows } = await import(moduleUrl);
const { formatTime } = await import(formatUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    disabled: false,
    type: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const clicked = [];
const tbody = makeNode('tbody');
renderUserRows(tbody, [
  {
    id: 7,
    email: 'me@example.com',
    nickname: '我',
    role: 'admin',
    status: 'active',
    frozen_reason: null,
    created_at: '2026-12-10T09:05:00',
    last_login_at: null,
  },
  {
    id: 8,
    email: 'bad@example.com',
    nickname: '坏',
    role: 'user',
    status: 'frozen',
    frozen_reason: '发布违规内容',
    created_at: '2026-12-09T01:02:03',
    last_login_at: '2026-12-10T10:00:00',
  },
], {
  selfId: 7,
  onFreeze: (user) => clicked.push('freeze:' + user.id),
  onUnfreeze: (user) => clicked.push('unfreeze:' + user.id),
}, doc);

const rows = tbody.children.map((row) => {
  const cells = row.children.slice(0, 7).map((cell) => cell.textContent);
  const action = row.children[7].children[0];
  return { cells, actionTag: action.tag, actionText: action.textContent };
});
tbody.children[1].children[7].children[0].listeners.click.forEach((fn) => fn());

process.stdout.write(JSON.stringify({
  problems: [
    freezeReasonProblem(''),
    freezeReasonProblem('   '),
    freezeReasonProblem('x'.repeat(201)),
    freezeReasonProblem('  发布违规内容  '),
  ],
  canModerate: [canModerate(7, { id: 7 }), canModerate(7, { id: 8 }), canModerate(null, { id: 8 })],
  times: [formatTime(null), formatTime('2026-12-10T09:05:00')],
  rows,
  clicked,
}));
"""


@requires_node
def test_admin_module_validates_reasons_and_renders_accounts(tmp_path: Path) -> None:
    """#51：原因必填且不超 200 字；自己不可操作；行里只有账号字段，没有图片/提示词。"""

    if not ADMIN_JS.is_file():
        pytest.fail("管理页逻辑应当在可测模块 static/js/admin.js 里（#51）")

    rendered = _run_harness(ADMIN_HARNESS, ADMIN_JS, tmp_path, FORMAT_JS.as_uri())
    problems = rendered["problems"]
    assert problems[0] != "" and problems[1] != ""
    assert problems[2] != ""
    assert problems[3] == ""
    assert rendered["canModerate"] == [False, True, False]
    # 后端给的是 naive UTC；页面必须换成本地时区（ADR-0006 §5），不能截字符串。
    local = datetime.fromisoformat("2026-12-10T09:05:00+00:00").astimezone()
    assert rendered["times"] == ["—", local.strftime("%Y-%m-%d %H:%M")]

    rows = rendered["rows"]
    assert rows[0]["cells"][0] == "me@example.com"
    assert rows[0]["cells"][2] == "管理员"
    assert rows[0]["cells"][3] == "正常"
    assert rows[0]["actionTag"] == "span"
    assert rows[0]["actionText"] == "（当前账号）"
    assert rows[1]["cells"][0] == "bad@example.com"
    assert rows[1]["cells"][2] == "用户"
    assert rows[1]["cells"][3] == "已冻结"
    assert rows[1]["cells"][4] == "发布违规内容"
    assert rows[1]["actionTag"] == "button"
    assert rows[1]["actionText"] == "解冻"
    assert rendered["clicked"] == ["unfreeze:8"]


def test_admin_page_lists_accounts_without_any_image_or_prompt_surface() -> None:
    """#51 的落点：管理页只读账号状态；不构造 img、不引用图片端点、不出现提示词。"""

    assert ADMIN_HTML.is_file(), "管理页 static/admin.html 应当在 #51 建出来"
    text = ADMIN_HTML.read_text(encoding="utf-8")
    for element in (
        "admin-status",
        "admin-users",
        "admin-prev",
        "admin-next",
        "freeze-dialog",
        "freeze-target",
        "freeze-reason",
        "freeze-confirm",
    ):
        assert f'id="{element}"' in text
    assert 'maxlength="200"' in text
    # 与用户页面同一条红线：管理端也看不到图片与提示词（ADR-0006 §6）。
    assert "img.src" not in text
    assert "<img" not in text.lower()
    assert "/images/" not in text
    assert "innerHTML" not in text
    assert "prompt" not in text.lower()


def test_admin_login_lands_on_the_admin_page(tmp_path: Path) -> None:
    """#51：管理员登录后直接落到 /admin.html，普通用户留在文生图页（可测的纯函数）。"""

    harness = """
const [, , moduleUrl] = process.argv;
const { landingPath } = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  admin: landingPath({ role: 'admin' }),
  user: landingPath({ role: 'user' }),
  guest: landingPath(null),
}));
"""
    rendered = _run_harness(harness, AUTH_JS, tmp_path)
    assert rendered == {"admin": "/admin.html", "user": None, "guest": None}

    index = INDEX_HTML.read_text(encoding="utf-8")
    assert "landingPath(user)" in index
    assert "window.location.href = landing" in index


@requires_node
def test_only_admins_see_the_admin_nav_entry(tmp_path: Path) -> None:
    """#76 / #108 / #122：后台入口只在管理员登录后出现；词库排在用户空间前；
    普通用户与游客没有后台。

    这条同时守住「后台是第六项、排在站点五项之后」——它是站点导航的一部分，
    不是塞进账号区的按钮。
    """

    harness = """
const [, , moduleUrl] = process.argv;
const { navItems } = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  admin: navItems({ nickname: '老板', email: 'boss@example.com', role: 'admin', status: 'active' }),
  user: navItems({ nickname: '小明', email: 'a@b.c', role: 'user', status: 'active' }),
  guest: navItems(null),
}));
"""
    rendered = _run_harness(harness, NAV_JS, tmp_path)
    admin_links = [item for item in rendered["admin"] if item["kind"] == "link"]
    assert [item["href"] for item in admin_links] == SITE_NAV_HREFS
    assert [item["label"] for item in admin_links] == SITE_NAV_LABELS
    for who in ("user", "guest"):
        links = [item for item in rendered[who] if item["kind"] == "link"]
        assert all(item["href"] != "/admin.html" for item in links)
        assert all("后台" not in item["label"] for item in rendered[who])
        assert any(item["href"] == "/lexicon.html" for item in links)


def test_home_page_is_an_entry_shell_not_the_generate_form() -> None:
    """#76：首页只做落地区——两个主入口 + 一段简介，不搬文生图表单，也不做营销页。"""

    assert HOME_HTML.is_file(), "首页壳应当落在 static/home.html（#76）"
    text = HOME_HTML.read_text(encoding="utf-8")
    assert '<header id="site-nav"></header>' in text
    assert 'href="/index.html"' in text
    assert 'href="/gallery.html"' in text
    assert "开始创作" in text
    assert "进入画廊" in text
    # 首页不是文生图表单：表单与结果区仍只在 index.html。
    assert 'id="generate-form"' not in text
    assert 'id="prompt"' not in text
    assert 'id="results"' not in text
    # 不做营销落地页：没有轮播、示例作品墙或成排的 CTA。
    assert "carousel" not in text.lower()
    assert "轮播" not in text


def test_every_page_mounts_the_same_shared_nav() -> None:
    """#76 AC：全局导航在所有页面一致可用；页面只接共享模块，不各抄一份导航。"""

    pages = sorted(STATIC_DIR.glob("*.html"))
    assert len(pages) >= 5, [page.name for page in pages]
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert '<header id="site-nav"></header>' in text, page.name
        assert "/js/nav.js" in text, page.name
        assert "renderNav(" in text, page.name
        # AC：深链接与刷新走真实 URL，不做 hash 路由。
        assert "location.hash" not in text, page.name
        assert "hashchange" not in text, page.name
        # 与既有页面同一条红线：不拼 innerHTML，也不构造取图地址。
        assert ".innerHTML" not in text, page.name
        assert "img.src" not in text, page.name
        assert "/images/" not in text, page.name


def test_login_entry_lands_on_the_only_auth_dialog() -> None:
    """#76：登录框只在文生图页；其它页面带 `?login=1` 过去，由那一页清参数并弹框。"""

    for page in (HOME_HTML, GALLERY_HTML, SPACE_HTML, ADMIN_HTML, LEXICON_HTML):
        text = page.read_text(encoding="utf-8")
        assert "/index.html?login=1" in text, page.name

    index = INDEX_HTML.read_text(encoding="utf-8")
    assert "openLoginFromSearch" in index
    # 弹过一次就把参数清掉：刷新不该反复弹框。
    assert "query.delete('login')" in index


GALLERY_HARNESS = """
const [, , moduleUrl, casesJson] = process.argv;
const gallery = await import(moduleUrl);
const cases = JSON.parse(casesJson);

function makeNode(tag) {
  return {
    tag: tag,
    children: [],
    textContent: '',
    hidden: false,
    disabled: false,
    className: '',
    src: '',
    alt: '',
    href: '',
    type: '',
    loading: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
const clicks = [];
const detailClicks = [];
const upscaleClicks = [];
gallery.renderGallery(cases.images, container, {
  onFavorite: (id, next) => clicks.push('favorite:' + id + ':' + next),
  onDelete: (id) => clicks.push('delete:' + id),
  // 详情入口（#52）：历史与收藏都从这里打开同一个弹窗。
  onDetail: (id) => detailClicks.push('detail:' + id),
  // 超分入口（#72）：只有 upscalable 的卡片才会有这个按钮。
  onUpscale: (id) => upscaleClicks.push('upscale:' + id),
}, doc);

// 收藏页只给 onFavorite + onDetail（票面 #50 的收藏 AC 只有下载 / 取消收藏，详情是 #52）。
const viewOnly = makeNode('div');
gallery.renderGallery(
  cases.images, viewOnly, { onFavorite: () => {}, onDetail: () => {} }, doc
);

// #71：加入 / 移出资产各画一次，按钮顺序与禁用态都在这里断言。
const assetClicks = [];
const addContainer = makeNode('div');
gallery.renderGallery(cases.images, addContainer, {
  onFavorite: () => {},
  onAddAsset: (id) => assetClicks.push('add:' + id),
  onDetail: () => {},
}, doc);
const removeContainer = makeNode('div');
gallery.renderGallery(cases.images.slice(0, 1), removeContainer, {
  onFavorite: () => {},
  onRemoveAsset: (id) => assetClicks.push('remove:' + id),
  onDetail: () => {},
}, doc);

function buttonsOf(containerNode, index) {
  return containerNode.children[index].children
    .filter((child) => child.tag === 'button')
    .map((button) => ({ text: button.textContent, disabled: button.disabled === true }));
}

function childrenOf(index) {
  return container.children[index].children;
}

function find(index, tag) {
  return childrenOf(index).find((child) => child.tag === tag);
}

const rendered = container.children.map((figure, index) => {
  const buttons = childrenOf(index).filter((child) => child.tag === 'button');
  return {
    src: find(index, 'img').src,
    alt: find(index, 'img').alt,
    caption: find(index, 'figcaption').textContent,
    href: find(index, 'a').href,
    clickable: find(index, 'img').className === 'detail-trigger',
    favoriteText: buttons[0].textContent,
    // 顺序固定：收藏 → 查看详情 →（历史才有的）删除。#52 的入口在两个页面都有。
    detailText: buttons[1].textContent,
    deleteText: buttons[2] ? buttons[2].textContent : null,
    // #72：超分按钮排在删除之后（历史才有删除，所以它在收藏页是第 3 个按钮）。
    upscaleText: (buttons.find((button) => button.textContent === '超分 4 倍') || {}).textContent
      || null,
  };
});

// 第一张点一次收藏：模块只报告"点完之后应该是什么"，不自己调后端。
if (container.children.length > 0) {
  childrenOf(0).find((child) => child.tag === 'button')
    .listeners.click.forEach((fn) => fn());
  // AC「点任意一张图」：图片本身也要能打开详情；显式按钮再点一次，两处都报告同一个 id。
  find(0, 'img').listeners.click.forEach((fn) => fn());
  const detailButton = childrenOf(0).filter((child) => child.tag === 'button')[1];
  (detailButton.listeners.click || []).forEach((fn) => fn());
  const upscaleButton = childrenOf(0).find(
    (child) => child.tag === 'button' && child.textContent === '超分 4 倍'
  );
  if (upscaleButton) {
    (upscaleButton.listeners.click || []).forEach((fn) => fn());
  }
}

// 第二张模拟 <img> 加载失败（410 的 JSON 也走这条路）。
let afterError = null;
if (container.children.length > 1) {
  const failedImg = find(1, 'img');
  (failedImg.listeners.error || []).forEach((fn) => fn());
  afterError = {
    imgHidden: failedImg.hidden === true,
    noticeHidden: find(1, 'p').hidden === true,
    hrefHidden: find(1, 'a').hidden === true,
    favoriteHidden: childrenOf(1).filter((child) => child.tag === 'button')[0].hidden === true,
    detailHidden: childrenOf(1).filter((child) => child.tag === 'button')[1].hidden === true,
  };
}

// 加入资产：第一张可点，第二张已在资产里（禁用）；点禁用按钮不发请求。
addContainer.children.forEach((figure) => {
  figure.children.filter((child) => child.tag === 'button').forEach((button) => {
    (button.listeners.click || []).forEach((fn) => fn());
  });
});
// 移出资产：只在资产面板里出现，点一下报告图片 id。
removeContainer.children.forEach((figure) => {
  figure.children.filter((child) => child.tag === 'button').forEach((button) => {
    (button.listeners.click || []).forEach((fn) => fn());
  });
});

process.stdout.write(JSON.stringify({
  cards: cases.images.map(gallery.cardView),
  rendered: rendered,
  clicks: clicks,
  detailClicks: detailClicks,
  upscaleClicks: upscaleClicks,
  labels: [gallery.favoriteLabel(false), gallery.favoriteLabel(true)],
  toggles: [gallery.toggleFavorite(false), gallery.toggleFavorite(true)],
  // pendingReset 的合并：加载中连点「加载更多」（append + append）必须仍是 append。
  merges: [
    gallery.mergePendingReset(false, false),
    gallery.mergePendingReset(false, true),
    gallery.mergePendingReset(true, false),
    gallery.mergePendingReset(true, true),
  ],
  empty: [
    gallery.emptyMessage('history', false),
    gallery.emptyMessage('history', true),
    gallery.emptyMessage('favorites', true),
  ],
  confirm: gallery.deleteConfirmText(),
  afterError: afterError,
  buttonsWhenDeleteIsAbsent: viewOnly.children.map(
    (figure) => figure.children.filter((child) => child.tag === 'button').length
  ),
  detailOnlyOnRequest: viewOnly.children.map(
    (figure) => figure.children.filter((child) => child.tag === 'button')
      .map((child) => child.textContent)
  ),
  assetButtons: addContainer.children.map((_, index) => buttonsOf(addContainer, index)),
  removeButtons: removeContainer.children.map((_, index) => buttonsOf(removeContainer, index)),
  assetClicks: assetClicks,
}));
"""


def _gallery(images: list[dict[str, Any]], tmp_path: Path) -> dict[str, Any]:
    if not GALLERY_JS.is_file():
        pytest.fail("历史/收藏的图片墙应当在可测模块 static/js/gallery.js 里（#50）")
    parsed: dict[str, Any] = _run_harness(
        GALLERY_HARNESS, GALLERY_JS, tmp_path, json.dumps({"images": images})
    )
    return parsed


def _card(
    image_id: int,
    *,
    favorited: bool = False,
    in_asset: bool = False,
    upscalable: bool = True,
) -> dict[str, Any]:
    url = f"/api/images/{image_id}"
    return {
        "id": image_id,
        "url": url,
        "download_url": f"{url}/download",
        "created_at": "2026-12-10T09:05:00",
        "width": 1024,
        "height": 768,
        "model_name": "Anima_base-v1.0",
        "favorited": favorited,
        "in_asset": in_asset,
        # #72：超分产物是 false（产物没有超分入口）。
        "upscalable": upscalable,
    }


@requires_node
def test_gallery_cards_use_the_api_fields_and_one_favorite_toggle(
    tmp_path: Path,
) -> None:
    """AC：卡片用后端给的 url/下载地址；收藏开关历史与收藏页共用同一份实现。"""

    rendered = _gallery([_card(7), _card(8, favorited=True)], tmp_path)
    cards = rendered["cards"]

    assert cards[0]["src"] == "/api/images/7"
    assert cards[0]["alt"] == "生成图片 7"
    assert cards[0]["downloadHref"] == "/api/images/7/download"
    assert cards[0]["favorited"] is False
    assert cards[0]["favoriteLabel"] == "收藏"
    # 后端给 naive UTC，页面按浏览器时区展示（与 #51 的管理页同一口径）。
    local = datetime.fromisoformat("2026-12-10T09:05:00+00:00").astimezone()
    expected_time = local.strftime("%Y-%m-%d %H:%M")
    assert cards[0]["caption"] == expected_time + " · 1024×768 · Anima_base-v1.0"

    assert cards[1]["favorited"] is True
    assert cards[1]["favoriteLabel"] == "取消收藏"

    # 点一下收藏 → 只有这一个地方决定新状态（不是各页面自己取反）。
    assert rendered["toggles"] == [True, False]
    assert rendered["labels"] == ["收藏", "取消收藏"]
    assert rendered["rendered"][0]["favoriteText"] == "收藏"
    assert rendered["rendered"][1]["favoriteText"] == "取消收藏"
    assert rendered["rendered"][0]["deleteText"] == "删除"
    # #52：历史与收藏都从同一张卡片打开详情；AC「点任意一张图」→ 图片本身也可点。
    assert rendered["rendered"][0]["detailText"] == "查看详情"
    assert rendered["rendered"][0]["clickable"] is True
    assert rendered["clicks"] == ["favorite:7:true"]
    assert rendered["detailClicks"] == ["detail:7", "detail:7"]
    # 收藏页不传 onDelete → 每格只有"收藏 / 查看详情"两个按钮，不出现删除。
    assert rendered["buttonsWhenDeleteIsAbsent"] == [2, 2]
    assert rendered["detailOnlyOnRequest"] == [["收藏", "查看详情"], ["取消收藏", "查看详情"]]
    # #72：普通生成图带超分入口，点一下只报告 id（提交由页面做）。
    assert rendered["rendered"][0]["upscaleText"] == "超分 4 倍"
    assert rendered["upscaleClicks"] == ["upscale:7"]


@requires_node
def test_gallery_hides_the_upscale_entry_for_products(tmp_path: Path) -> None:
    """AC：产物没有超分入口——卡片判据来自服务端的 `upscalable`，前端不自己推导。"""

    rendered = _gallery([_card(7), _card(9, upscalable=False)], tmp_path)

    assert [card["upscalable"] for card in rendered["cards"]] == [True, False]
    assert [row["upscaleText"] for row in rendered["rendered"]] == ["超分 4 倍", None]
    assert rendered["upscaleClicks"] == ["upscale:7"]


@requires_node
def test_gallery_offers_asset_actions_only_when_configured(tmp_path: Path) -> None:
    """#71：历史/收藏给「加入资产」（已在资产里时禁用）；资产面板给「移出资产」。"""

    rendered = _gallery([_card(7), _card(8, in_asset=True)], tmp_path)

    assert [card["inAsset"] for card in rendered["cards"]] == [False, True]
    assert [card["assetLabel"] for card in rendered["cards"]] == ["加入资产", "已在资产"]

    # 加入资产：第一张可点，第二张已禁用；点禁用按钮不发请求（幂等靠服务端，页面也不重复发）。
    assert rendered["assetButtons"][0] == [
        {"text": "收藏", "disabled": False},
        {"text": "加入资产", "disabled": False},
        {"text": "查看详情", "disabled": False},
    ]
    assert rendered["assetButtons"][1] == [
        {"text": "收藏", "disabled": False},
        {"text": "已在资产", "disabled": True},
        {"text": "查看详情", "disabled": False},
    ]
    # 移出资产只出现在资产面板（调用方给了 onRemoveAsset）；只摘标记，不用危险色。
    assert rendered["removeButtons"][0] == [
        {"text": "收藏", "disabled": False},
        {"text": "查看详情", "disabled": False},
        {"text": "移出资产", "disabled": False},
    ]
    assert rendered["assetClicks"] == ["add:7", "remove:7"]


@requires_node
def test_gallery_empty_states_and_delete_warning_are_explicit(tmp_path: Path) -> None:
    """AC：游客看到"登录后查看"；收藏为空有自己的空态；删除确认必须提到收藏也没了。"""

    rendered = _gallery([], tmp_path)

    guest, history, favorites = rendered["empty"]
    assert guest == "登录后查看"
    assert "生成" in history
    assert "收藏" in favorites
    assert "收藏" in rendered["confirm"]
    assert rendered["rendered"] == []


@requires_node
def test_failed_image_hides_its_download_favorite_and_detail_entries(tmp_path: Path) -> None:
    """AC：过期/被清理的图不留下会 410 的入口（下载 / 收藏 / 详情，与结果页 #4 同一套降级）。"""

    rendered = _gallery([_card(7), _card(9)], tmp_path)

    assert rendered["afterError"] == {
        "imgHidden": True,
        "noticeHidden": False,
        "hrefHidden": True,
        "favoriteHidden": True,
        "detailHidden": True,
    }


def test_space_page_renders_history_and_favorites_through_the_gallery_module() -> None:
    """#50 的落点：两格各有自己的列表、空态与"加载更多"，页面不自己拼取图地址。"""

    text = SPACE_HTML.read_text(encoding="utf-8")
    for element in (
        "history-gallery",
        "history-status",
        "history-more",
        "favorites-gallery",
        "favorites-status",
        "favorites-more",
    ):
        assert f'id="{element}"' in text, element
    assert "/js/gallery.js" in text
    # 游客两格都走同一个空态出口（登录后查看），而不是一张白板。
    assert "emptyMessage(state.scope, account !== null)" in text
    # 删除只在历史里出现：收藏页保持票面的"下载 / 取消收藏"。
    assert "state.scope === 'history'" in text
    # 复审 blocker 1：加载中禁用「加载更多」，补跑按调用方意图而不是硬编码重拉第一页。
    assert "state.moreEl.disabled = state.loading" in text
    assert "loadGallery(state, resetNext)" in text
    # #77 交叉审 blocker 1：错误提示必须切到 `.bad`，不能三个分区一个颜色。
    assert "setStatusLine(state.statusEl, state.error, 'bad')" in text
    assert re.search(r"setStatusLine\(\s*messagesStatusEl,[^)]*'bad'", text, re.S)
    # 与文生图页同一条红线：不构造 img.src，也不引用图片端点（红线的断言只在模块里出现）。
    assert "img.src" not in text
    assert "/images/" not in text
    assert "innerHTML" not in text


@requires_node
def test_a_second_load_more_while_loading_still_pages_forward(tmp_path: Path) -> None:
    """复审 blocker 1：连点两次「加载更多」时，补跑的那轮不能变成"重拉第一页"。"""

    rendered = _gallery([], tmp_path)

    # (pending, 新请求) → 是否重载：append+append 仍是 append；任何一次 reset 都保留 reset。
    assert rendered["merges"] == [False, True, True, True]


ASSET_HARNESS = """
const [, , moduleUrl] = process.argv;
const asset = await import(moduleUrl);
const images = [
  { id: 7, in_asset: false },
  { id: 8, in_asset: false },
];
process.stdout.write(JSON.stringify({
  canAdd: [
    asset.canAddToAsset({ id: 7 }),
    asset.canAddToAsset({ id: null, blocked: true }),
    asset.canAddToAsset({ id: null }),
    asset.canAddToAsset(null),
  ],
  labels: [asset.assetButtonLabel(false), asset.assetButtonLabel(true)],
  empty: [asset.assetEmptyMessage(false), asset.assetEmptyMessage(true)],
  errors: [
    asset.assetErrorText({ code: 'E_ASSET_FULL', message: '资产已达上限' }),
    asset.assetErrorText({ code: 'E_IMAGE_GONE', message: 'x' }),
    asset.assetErrorText({ status: 500, message: '服务器出错' }),
    asset.assetErrorText(null),
  ],
  removeErrors: [
    asset.removeAssetErrorText({ status: 404 }),
    asset.removeAssetErrorText({ message: '网络错误' }),
  ],
  flagged: asset.applyAssetFlag(images, 7, true).map((item) => item.in_asset),
}));
"""


@requires_node
def test_asset_module_owns_the_entry_labels_and_errors(tmp_path: Path) -> None:
    """#71：入口判定、按钮文案与标记同步只有一份；配额满 / 过期各有明确的一句话。"""

    if not ASSET_JS.is_file():
        pytest.fail("资产的判定与文案应当在可测模块 static/js/asset.js 里（#71）")

    rendered = _run_harness(ASSET_HARNESS, ASSET_JS, tmp_path)

    assert rendered["canAdd"] == [True, False, False, False]
    assert rendered["labels"] == ["加入资产", "已在资产"]
    assert rendered["empty"] == [
        "登录后查看",
        "还没有资产：在历史或收藏里点「加入资产」。",
    ]
    assert rendered["errors"] == [
        "资产已达上限，请先在资产面板里移出一些图片。",
        "这张图已过期，无法加入资产。",
        "服务器出错",
        "加入资产失败，请稍后再试。",
    ]
    assert rendered["removeErrors"] == ["这张图不在资产里了。", "网络错误"]
    # 同一张图在多个列表里出现时，加入 / 移出后一起改标记。
    assert rendered["flagged"] == [True, False]


@requires_node
def test_asset_card_shows_when_the_image_was_added(tmp_path: Path) -> None:
    """#71：资产卡片的标题带「加入于」，这是 `added_at` 的唯一消费点（不是白存的字段）。"""

    card = _card(9, in_asset=True)
    card["added_at"] = "2026-12-11T02:00:00"

    caption = _gallery([card], tmp_path)["cards"][0]["caption"]
    local = datetime.fromisoformat("2026-12-11T02:00:00+00:00").astimezone()
    assert caption.endswith(" · 加入于 " + local.strftime("%Y-%m-%d %H:%M"))
    # 历史 / 收藏卡片没有 added_at：标题不多一段尾巴。
    assert "加入于" not in _gallery([_card(7)], tmp_path)["cards"][0]["caption"]


RESULTS_DETAIL_HARNESS = """
const [, , resultsUrl, taskJson] = process.argv;
const { renderImages } = await import(resultsUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    hidden: false,
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag), createTextNode: (text) => ({ text }) };
const container = makeNode('div');
const clicks = [];
const imgClicks = [];
renderImages(JSON.parse(taskJson), container, doc, { onDetail: (id) => clicks.push(id) });

const entries = container.children.map((figure) =>
  figure.children.filter((child) => child.tag === 'button').map((button) => button.textContent)
);
container.children.forEach((figure) => {
  figure.children
    .filter((child) => child.tag === 'button')
    .forEach((button) => (button.listeners.click || []).forEach((fn) => fn()));
  // AC「点任意一张图」：图片本身也是入口（被拦的图不该有 click）。
  const img = figure.children.find((child) => child.tag === 'img');
  (img.listeners.click || []).forEach(function () { imgClicks.push(true); });
});
process.stdout.write(JSON.stringify({
  entries: entries,
  clicks: clicks,
  imgClickCount: imgClicks.length,
}));
"""


@requires_node
def test_task_result_page_opens_detail_only_for_images_with_an_id(tmp_path: Path) -> None:
    """#52 AC：结果页也是详情入口；被拦的图没有 id，不能开一个空弹窗。"""

    if not DETAIL_JS.is_file():
        pytest.fail("图片详情应当在可测模块 static/js/detail.js 里（#52）")
    rendered = _run_harness(
        RESULTS_DETAIL_HARNESS,
        RESULTS_JS,
        tmp_path,
        json.dumps(_task(_image(0, 11), _image(1, None, blocked=True), _image(2, 13))),
    )

    assert rendered["entries"] == [["查看详情"], [], ["查看详情"]]
    assert rendered["clicks"] == [11, 13]
    # 可点的是"有 id 的图"：两张干净图各有图片点击入口，被拦那张没有。
    assert rendered["imgClickCount"] == 2


RESULTS_UPSCALE_HARNESS = """
const [, , resultsUrl, taskJson] = process.argv;
const { renderImages } = await import(resultsUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    hidden: false,
    className: '',
    src: '',
    alt: '',
    href: '',
    type: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag), createTextNode: (text) => ({ text }) };
const container = makeNode('div');
const upscaleClicks = [];
renderImages(JSON.parse(taskJson), container, doc, {
  onDetail: () => {},
  onUpscale: (id) => upscaleClicks.push(id),
});

const rendered = container.children.map((figure) => {
  const caption = figure.children.find((child) => child.tag === 'figcaption');
  const upscale = figure.children.find(
    (child) => child.tag === 'button' && child.textContent === '超分 4 倍'
  );
  return {
    caption: [caption.textContent, ...caption.children.map((child) => child.text ?? '')].join(''),
    alt: figure.children.find((child) => child.tag === 'img').alt,
    upscale: upscale !== undefined,
  };
});

// 点第一张的超分：结果区只报告 id，提交由页面做。
const first = container.children[0].children.find(
  (child) => child.tag === 'button' && child.textContent === '超分 4 倍'
);
if (first) {
  first.listeners.click.forEach((fn) => fn());
}
process.stdout.write(JSON.stringify({ rendered, upscaleClicks }));
"""


@requires_node
def test_result_page_offers_upscale_only_for_upscalable_images(tmp_path: Path) -> None:
    """#72 AC：结果区只在「可超分」时出现入口；超分产物自己没有第二个入口。"""

    rendered = _run_harness(
        RESULTS_UPSCALE_HARNESS,
        RESULTS_JS,
        tmp_path,
        json.dumps(_task(_image(0, 11), _image(1, None, blocked=True))),
    )

    assert [card["upscale"] for card in rendered["rendered"]] == [True, False]
    assert rendered["upscaleClicks"] == [11]


@requires_node
def test_result_page_labels_the_upscale_product_as_such(tmp_path: Path) -> None:
    """AC：产物不出现超分入口；结果区把超分任务的那一张说成「超分结果」而不是「第 1 张」。"""

    task = _task(_image(0, 21, upscalable=False))
    task["kind"] = "upscale"
    rendered = _run_harness(RESULTS_UPSCALE_HARNESS, RESULTS_JS, tmp_path, json.dumps(task))

    assert rendered["rendered"][0]["upscale"] is False
    # 下载链接跟在 caption 后面，所以拼接结果带一个分隔符。
    assert rendered["rendered"][0]["caption"] == "超分结果（4 倍） · "
    assert rendered["rendered"][0]["alt"] == "超分结果"
    assert rendered["upscaleClicks"] == []


DETAIL_HARNESS = """
const [, , moduleUrl, galleryUrl, detailJson] = process.argv;
const detail = await import(moduleUrl);
const gallery = await import(galleryUrl);
const payload = JSON.parse(detailJson);

function makeNode(tag) {
  return {
    tag: tag,
    children: [],
    textContent: '',
    hidden: false,
    disabled: false,
    className: '',
    src: '',
    alt: '',
    href: '',
    target: '',
    type: '',
    attributes: {},
    listeners: {},
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };

// 1) 入口判定（唯一实现住在 gallery.js）：没有 id / 被拦 / 空值都不给详情入口。
const canOpen = [
  gallery.canOpenDetail({ id: 7 }),
  gallery.canOpenDetail({ id: null, blocked: true, url: '/censored.jpg' }),
  gallery.canOpenDetail({ id: null }),
  gallery.canOpenDetail({}),
  gallery.canOpenDetail(null),
];

// 2) 元数据行：固定顺序；负向词只展示后端给的那份（强制词不在这里出现）。
const rows = detail.detailRows(payload);
const emptyRows = detail.detailRows(Object.assign({}, payload, { negative_prompt: '' }));

// 3) 复用参数 → 高级模式表单值。
const reuse = detail.reuseFormValues(payload);

// 4) renderDetail 只写 DOM：同一份数据可以被重复渲染。
const els = {
  img: makeNode('img'),
  meta: makeNode('dl'),
  download: makeNode('a'),
  favorite: makeNode('button'),
  asset: makeNode('button'),
  upscale: makeNode('button'),
  reuse: makeNode('button'),
  status: makeNode('p'),
};
detail.renderDetail(payload, els, doc);
const rendered = {
  src: els.img.src,
  alt: els.img.alt,
  href: els.download.href,
  favoriteText: els.favorite.textContent,
  assetText: els.asset.textContent,
  assetDisabled: els.asset.disabled === true,
  upscaleText: els.upscale.textContent,
  upscaleHidden: els.upscale.hidden === true,
  meta: els.meta.children.map((child) => child.textContent),
};

// 5) 弹窗：open → 收藏（复用唯一开关）→ 复用参数（关弹窗后交给页面回填）。
function makeDialog() {
  return {
    open: false,
    children: [],
    replaceChildren() {
      this.children.length = 0;
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    showModal() {
      this.open = true;
    },
    close() {
      this.open = false;
    },
  };
}

const loadedIds = [];
const favoriteCalls = [];
const changed = [];
const reused = [];
const assetCalls = [];
const assetChanged = [];
const upscaleCalls = [];
const waitedTasks = [];
let dialogOpenWhenReused = null;
const dialog = makeDialog();
const panel = detail.mountDetailDialog(dialog, {
  doc: doc,
  loadDetail: async (id) => {
    loadedIds.push(id);
    return payload;
  },
  setFavorite: async (id, favorited) => {
    favoriteCalls.push([id, favorited]);
    return Object.assign({}, payload, { favorited: favorited });
  },
  addAsset: async (id) => {
    assetCalls.push(id);
    return Object.assign({}, payload, { id: id, in_asset: true });
  },
  onFavoriteChanged: (updated) => {
    changed.push(updated.favorited);
  },
  onAssetChanged: (updated) => {
    assetChanged.push(updated.in_asset);
  },
  onReuse: (value) => {
    dialogOpenWhenReused = dialog.open;
    reused.push(value);
  },
  // #72：超分提交与轮询都由页面注入（弹窗自己不 fetch）。
  upscale: async (id) => {
    upscaleCalls.push(id);
    return { task_id: 't1', image_id: null };
  },
  waitForTask: async (taskId) => {
    waitedTasks.push(taskId);
    return { status: 'completed', images: [{ id: 12 }] };
  },
});

await panel.open(7);
const opened = {
  dialogOpen: dialog.open === true,
  // 快照而不是引用：后面点超分会再 open 一次产物，直接存数组会被后续操作改掉。
  loadedIds: loadedIds.slice(),
  src: panel.elements.img.src,
  favoriteText: panel.elements.favorite.textContent,
  assetText: panel.elements.asset.textContent,
  assetHidden: panel.elements.asset.hidden === true,
  status: panel.elements.status.textContent,
  statusRole: panel.elements.status.attributes.role,
  reuseDisabled: panel.elements.reuse.disabled === true,
};

// 图片在详情取到之后失效：不留坏图标，给一句明确的话（与卡片同一降级口径）。
panel.elements.img.listeners.error[0]();
const afterImageError = {
  hidden: panel.elements.img.hidden === true,
  status: panel.elements.status.textContent,
};

// 点收藏：模块只报"点完之后应该是什么"，真正的请求交给注入的 setFavorite。
await panel.elements.favorite.listeners.click[0]();
const afterFavorite = {
  calls: favoriteCalls,
  label: panel.elements.favorite.textContent,
  changed: changed,
};

// 点「加入资产」（#71）：请求交给注入的 addAsset；成功后按钮变成「已在资产」并禁用。
await panel.elements.asset.listeners.click[0]();
const afterAsset = {
  calls: assetCalls,
  label: panel.elements.asset.textContent,
  disabled: panel.elements.asset.disabled === true,
  changed: assetChanged,
};
// 再点一次：已经加入过就不该再发请求（幂等由服务端保证，页面也不重复发）。
await panel.elements.asset.listeners.click[0]();
afterAsset.callsAfterSecondClick = assetCalls.length;

// 点超分：提交（幂等由服务端兜底）→ 轮询到终态 → 自动打开产物详情。
await panel.elements.upscale.listeners.click[0]();
const afterUpscale = {
  calls: upscaleCalls,
  waited: waitedTasks,
  loadedIds: loadedIds.slice(),
  status: panel.elements.status.textContent,
};

// 点复用：先关弹窗，再把详情交给页面（页面负责切高级模式 + 回填 + 提示）。
panel.elements.reuse.listeners.click[0]();
const afterReuse = { dialogOpen: dialogOpenWhenReused, seeds: reused.map((v) => v.seed) };

// 6) 加载失败：过期图不留下任何会 410 的入口。
const errorDialog = makeDialog();
const errorPanel = detail.mountDetailDialog(errorDialog, {
  doc: doc,
  loadDetail: async () => {
    throw { status: 410 };
  },
  setFavorite: async () => {
    throw new Error('不该被调用');
  },
  onReuse: () => {},
});
await errorPanel.open(9);
const failed = {
  dialogOpen: errorDialog.open === true,
  status: errorPanel.elements.status.textContent,
  statusClass: errorPanel.elements.status.className,
  statusRole: errorPanel.elements.status.attributes.role,
  reuseDisabled: errorPanel.elements.reuse.disabled === true,
  favoriteHidden: errorPanel.elements.favorite.hidden === true,
  assetHidden: errorPanel.elements.asset.hidden === true,
  downloadHidden: errorPanel.elements.download.hidden === true,
  upscaleHidden: errorPanel.elements.upscale.hidden === true,
};

// 7) 已有产物的源图：按钮变成「查看超分产物」，点它打开产物而不是再提交一次。
const productDialog = makeDialog();
const productIds = [];
const productSubmits = [];
const productPanel = detail.mountDetailDialog(productDialog, {
  doc: doc,
  loadDetail: async (id) => {
    productIds.push(id);
    return Object.assign({}, payload, { upscale_image_id: 9 });
  },
  setFavorite: async () => Object.assign({}, payload, { favorited: true }),
  onReuse: () => {},
  upscale: async (id) => {
    productSubmits.push(id);
    return { task_id: null, image_id: 9 };
  },
  waitForTask: async () => ({ status: 'completed', images: [] }),
});
await productPanel.open(7);
const withProduct = {
  text: productPanel.elements.upscale.textContent,
  hidden: productPanel.elements.upscale.hidden === true,
};
await productPanel.elements.upscale.listeners.click[0]();
const afterProductClick = { ids: productIds, submits: productSubmits };

// 8) 地址栏里的 ?reuse=：只认正整数图片 id。
const reuseIds = [
  detail.reuseImageId('?reuse=7'),
  detail.reuseImageId('?task=abc&reuse=12'),
  detail.reuseImageId('?task=abc'),
  detail.reuseImageId('?reuse=abc'),
  detail.reuseImageId('?reuse=0'),
  detail.reuseImageId(''),
];

process.stdout.write(JSON.stringify({
  canOpen: canOpen,
  rows: rows,
  emptyNegative: emptyRows[emptyRows.length - 1],
  reuse: reuse,
  rendered: rendered,
  opened: opened,
  afterImageError: afterImageError,
  afterFavorite: afterFavorite,
  afterAsset: afterAsset,
  afterUpscale: afterUpscale,
  afterReuse: afterReuse,
  failed: failed,
  withProduct: withProduct,
  afterProductClick: afterProductClick,
  reuseIds: reuseIds,
}));
"""


def _detail_payload() -> dict[str, Any]:
    return {
        "id": 7,
        "url": "/api/images/7",
        "download_url": "/api/images/7/download",
        "created_at": "2026-12-10T09:05:00",
        "favorited": False,
        "in_asset": False,
        "width": 768,
        "height": 1024,
        "model": "Anima_base-v1.0",
        "model_name": "Anima_base-v1.0",
        "prompt": "masterpiece, 1girl, reading, library",
        "negative_prompt": "worst quality, low quality",
        "steps": 12,
        "cfg": 4.5,
        "sampler": "dpmpp_2m",
        "scheduler": "karras",
        "denoise": 0.75,
        "seed": 42,
        "mode": "advanced",
        # #72：普通生成图能超分，且还没有产物。
        "upscalable": True,
        "upscale_image_id": None,
    }


def _detail(payload: dict[str, Any] | None, tmp_path: Path) -> dict[str, Any]:
    if not DETAIL_JS.is_file():
        pytest.fail("图片详情应当在可测模块 static/js/detail.js 里（#52）")
    parsed: dict[str, Any] = _run_harness(
        DETAIL_HARNESS,
        DETAIL_JS,
        tmp_path,
        GALLERY_JS.as_uri(),
        json.dumps(payload or _detail_payload()),
    )
    return parsed


@requires_node
def test_detail_modal_shows_every_metadata_row_from_the_api(tmp_path: Path) -> None:
    """AC：弹窗展示完整元数据；负向提示词是后端给的那份，弹窗不自己拼、不藏字段。"""

    rendered = _detail(None, tmp_path)

    assert rendered["rows"] == [
        {"label": "模型", "value": "Anima_base-v1.0"},
        {"label": "尺寸", "value": "768×1024"},
        {"label": "模式", "value": "高级"},
        {"label": "步数", "value": "12"},
        {"label": "CFG", "value": "4.5"},
        {"label": "采样器", "value": "dpmpp_2m"},
        {"label": "调度器", "value": "karras"},
        {"label": "降噪", "value": "0.75"},
        {"label": "种子", "value": "42"},
        {"label": "正向提示词", "value": "masterpiece, 1girl, reading, library"},
        {"label": "负向提示词", "value": "worst quality, low quality"},
    ]
    # 空负向词有明确占位，不是一片空白（用户会以为渲染失败）。
    assert rendered["emptyNegative"]["value"] == "（无）"

    # 渲染产物：放大图用展示图原尺寸（后端给的 url），"查看原图"走下载端点。
    assert rendered["rendered"]["src"] == "/api/images/7"
    assert rendered["rendered"]["alt"] == "生成图片 7"
    assert rendered["rendered"]["href"] == "/api/images/7/download"
    assert rendered["rendered"]["favoriteText"] == "收藏"
    # #71：详情里的「加入资产」按钮也来自 asset.js 的唯一文案。
    assert rendered["rendered"]["assetText"] == "加入资产"
    assert rendered["rendered"]["assetDisabled"] is False
    assert rendered["rendered"]["meta"][:4] == ["模型", "Anima_base-v1.0", "尺寸", "768×1024"]
    assert len(rendered["rendered"]["meta"]) == 22
    # 展示图在打开后才被清理：收起坏图并给一句话（不留一个破图标）。
    assert rendered["afterImageError"] == {
        "hidden": True,
        "status": "图片已不可用（可能已过期）。",
    }


@requires_node
def test_detail_entry_is_impossible_for_blocked_or_id_less_images(tmp_path: Path) -> None:
    """AC：被拦的图、没有 id 的图没有入口——判定只有 `canOpenDetail` 一处。"""

    assert _detail(None, tmp_path)["canOpen"] == [True, False, False, False, False]


@requires_node
def test_detail_reuse_params_switch_to_advanced_and_keep_the_original_seed(
    tmp_path: Path,
) -> None:
    """AC：「复用参数」= 关弹窗 → 切高级模式 → 回填全部参数（含尺寸），seed 保留原值。"""

    rendered = _detail(None, tmp_path)

    assert rendered["reuse"] == {
        "mode": "advanced",
        "prompt": "masterpiece, 1girl, reading, library",
        "model": "Anima_base-v1.0",
        "negativePrompt": "worst quality, low quality",
        "customSize": True,
        "customWidth": "768",
        "customHeight": "1024",
        "seed": "42",
        "steps": "12",
        "cfg": "4.5",
        "denoise": "0.75",
        "samplerName": "dpmpp_2m",
        "scheduler": "karras",
    }
    # 复用一定先关弹窗，再把详情交给页面（页面负责切模式与提示"已回填"）。
    assert rendered["afterReuse"] == {"dialogOpen": False, "seeds": [42]}


@requires_node
def test_detail_modal_favorite_toggle_reuses_the_gallery_switch(tmp_path: Path) -> None:
    """AC：收藏 / 取消收藏复用历史票的单一开关模块，不另写实现。"""

    rendered = _detail(None, tmp_path)

    assert rendered["opened"] == {
        "dialogOpen": True,
        "loadedIds": [7],
        "src": "/api/images/7",
        "favoriteText": "收藏",
        "assetText": "加入资产",
        "assetHidden": False,
        "status": "",
        # 正常提示是 status；失败提示切到 alert（#77 交叉审 blocker 2）。
        "statusRole": "status",
        "reuseDisabled": False,
    }
    # 点一下 → 同一个 toggleFavorite 判定（false → true），由页面注入的 setFavorite 落库。
    assert rendered["afterFavorite"] == {
        "calls": [[7, True]],
        "label": "取消收藏",
        "changed": [True],
    }


@requires_node
def test_detail_modal_can_add_the_image_to_assets_once(tmp_path: Path) -> None:
    """#71：详情里的「加入资产」只发一次请求；成功后变成「已在资产」并通知页面同步卡片。"""

    after_asset = _detail(None, tmp_path)["afterAsset"]

    assert after_asset["calls"] == [7]
    assert after_asset["label"] == "已在资产"
    assert after_asset["disabled"] is True
    assert after_asset["changed"] == [True]
    # 再点一次不再发请求（服务端幂等兜底，页面也不重复发）。
    assert after_asset["callsAfterSecondClick"] == 1


@requires_node
def test_detail_load_failure_hides_the_actions_that_would_410(tmp_path: Path) -> None:
    """过期图（410）打开详情：给一句明确的话，不留会 410 的下载 / 收藏 / 复用入口。"""

    failed = _detail(None, tmp_path)["failed"]

    assert failed == {
        "dialogOpen": True,
        "status": "这张图已过期，无法查看详情。",
        # #77：失败提示走同一套语气（.bad），状态位带 role，读屏与样式都不各写一套。
        "statusClass": "bad",
        "statusRole": "alert",
        "reuseDisabled": True,
        "favoriteHidden": True,
        "assetHidden": True,
        "downloadHidden": True,
        "upscaleHidden": True,
    }


@requires_node
def test_reuse_query_only_accepts_a_positive_image_id(tmp_path: Path) -> None:
    """空间页回文生图页复用参数走 `?reuse=<id>`：只认正整数，别把垃圾参数当图片 id。"""

    assert _detail(None, tmp_path)["reuseIds"] == [7, 12, None, None, None, None]


@requires_node
def test_detail_offers_upscale_and_opens_the_new_image(tmp_path: Path) -> None:
    """AC：详情弹层是超分入口之一；排队的任务由页面注入的轮询跑完，再打开产物。"""

    rendered = _detail(None, tmp_path)

    assert rendered["rendered"]["upscaleText"] == "超分 4 倍"
    assert rendered["rendered"]["upscaleHidden"] is False
    assert rendered["afterUpscale"] == {
        "calls": [7],
        "waited": ["t1"],
        "loadedIds": [7, 12],
        # 打开产物后 status 由 open() 清空（详情本身就是结果，不需要再挂一行提示）。
        "status": "",
    }


@requires_node
def test_detail_hides_upscale_for_the_product_itself(tmp_path: Path) -> None:
    """AC：产物没有超分入口——详情是五处入口里最后一道，也要守住。"""

    payload = dict(_detail_payload(), upscalable=False, upscale_image_id=None)
    rendered = _detail(payload, tmp_path)

    assert rendered["rendered"]["upscaleHidden"] is True


@requires_node
def test_detail_links_to_the_existing_product_instead_of_running_again(tmp_path: Path) -> None:
    """AC：详情返回已有产物 id；按钮变成「查看超分产物」，点了不再提交一次（幂等）。"""

    rendered = _detail(None, tmp_path)

    assert rendered["withProduct"] == {"text": "查看超分产物", "hidden": False}
    assert rendered["afterProductClick"] == {"ids": [7, 9], "submits": []}


UPSCALE_HARNESS = """
const [, , moduleUrl] = process.argv;
const upscale = await import(moduleUrl);

function makeNode(tag) {
  return {
    tag,
    textContent: '',
    className: '',
    type: '',
    hidden: false,
    listeners: {},
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const clicks = [];
const button = upscale.upscaleButton(doc, 7, (id) => clicks.push(id));
button.listeners.click.forEach((fn) => fn());

process.stdout.write(JSON.stringify({
  canUpscale: [
    upscale.canUpscale({ id: 7, upscalable: true }),
    upscale.canUpscale({ id: 9, upscalable: false }),
    upscale.canUpscale({ id: null, upscalable: true }),
    upscale.canUpscale({ id: 7, upscalable: true, blocked: true }),
    upscale.canUpscale({ id: 7 }),
    upscale.canUpscale(null),
  ],
  button: {
    text: button.textContent,
    className: button.className,
    type: button.type,
    clicks,
  },
  submitted: [
    upscale.upscaleSubmittedText({ task_id: 't1', image_id: null }),
    upscale.upscaleSubmittedText({ task_id: null, image_id: 21 }),
  ],
  hasProduct: [
    upscale.hasProduct({ task_id: 't1', image_id: null }),
    upscale.hasProduct({ task_id: null, image_id: 21 }),
    upscale.hasProduct(null),
  ],
  labels: [
    upscale.upscaleButtonLabel({ upscale_image_id: null }),
    upscale.upscaleButtonLabel({ upscale_image_id: 9 }),
    upscale.upscaleButtonLabel(null),
  ],
  done: [
    upscale.upscaleDoneText({ status: 'completed', images: [{ id: 21 }] }),
    upscale.upscaleDoneText({
      status: 'failed',
      error: { code: 'E_COMFY_DOWN', message: '连不上图像生成服务' },
    }),
  ],
}));
"""


@requires_node
def test_upscale_entry_judgement_and_copy_live_in_one_module(tmp_path: Path) -> None:
    """#72：五处入口共用同一份判定与按钮；产物 / 命中图 / 没有 id 的图都不给入口。"""

    if not UPSCALE_JS.is_file():
        pytest.fail("超分入口应当在可测模块 static/js/upscale.js 里（#72）")
    rendered = _run_harness(UPSCALE_HARNESS, UPSCALE_JS, tmp_path)

    assert rendered["canUpscale"] == [True, False, False, False, False, False]
    assert rendered["button"] == {
        "text": "超分 4 倍",
        "className": "btn",
        "type": "button",
        "clicks": [7],
    }
    assert rendered["submitted"] == [
        "已提交超分任务，正在排队…",
        "这张图已经超分过了（图片 #21），不会重复跑。",
    ]
    # 「已有产物」的判定与按钮文案也只有这一份（三处入口不再各抄一段 `!== null`）。
    assert rendered["hasProduct"] == [False, True, False]
    assert rendered["labels"] == ["超分 4 倍", "查看超分产物", "超分 4 倍"]
    # 完成文案要说清"新图是另一张"以及下载是原尺寸；失败文案带稳定错误码。
    assert "新图 #21" in rendered["done"][0]
    assert "4 倍" in rendered["done"][0]
    assert rendered["done"][1] == "超分失败：E_COMFY_DOWN — 连不上图像生成服务"


def test_both_user_pages_wire_the_upscale_entry() -> None:
    """AC：结果区 / 历史 / 收藏 / 详情都能发起超分——页面把提交与轮询都接到同一份实现。"""

    for page in (INDEX_HTML, SPACE_HTML):
        text = page.read_text(encoding="utf-8")
        assert "/js/upscale.js" in text, page.name
        assert "upscaleImage" in text, page.name
        # 详情弹窗自己不认识 HTTP：提交与轮询由页面注入。
        assert "upscale: upscaleImage" in text, page.name
        assert "waitForTask" in text, page.name
        # 卡片 / 结果区的入口由模块挂，页面只提供回调。
        assert "onUpscale" in text, page.name
    # #71 的三个分区（历史 / 收藏 / 资产）共用 galleryActions，所以资产面板也自动带超分入口；
    # 这里守住"不是只给历史和收藏单独挂了一份"。
    space = SPACE_HTML.read_text(encoding="utf-8")
    assert "function galleryActions(state)" in space
    assert "renderGallery(state.images, state.el, galleryActions(state))" in space


def test_space_page_opens_the_shared_detail_dialog_from_history_and_favorites() -> None:
    """AC：历史 / 收藏都能打开同一个弹窗；详情走模块与详情端点，页面不拼取图地址。"""

    text = SPACE_HTML.read_text(encoding="utf-8")

    assert 'id="detail-dialog"' in text
    assert "/js/detail.js" in text
    assert "mountDetailDialog" in text
    assert "imageDetail" in text
    # 收藏开关仍然只有 api.setFavorite 一个落点（详情不另写一份）。
    assert "setFavorite: setFavorite" in text
    # 历史与收藏共用同一面墙，因此两个入口都走同一个 onDetail。
    assert "onDetail:" in text
    # 复用参数要回文生图页的高级模式：空间页只负责跳转，不自己造表单。
    assert "reuse=" in text
    # 与文生图页同一条红线：页面不构造 img.src，也不引用图片端点。
    assert "img.src" not in text
    assert "/images/" not in text
    assert "innerHTML" not in text


def test_index_page_opens_the_detail_dialog_and_reuse_fills_every_advanced_field() -> None:
    """AC：任务结果页也是入口；「复用参数」切高级模式并回填全部参数（seed 保留原值）。"""

    text = INDEX_HTML.read_text(encoding="utf-8")

    assert 'id="detail-dialog"' in text
    assert "/js/detail.js" in text
    assert "mountDetailDialog" in text
    assert "reuseFormValues" in text
    assert "reuseImageId" in text
    # 结果页的详情入口（被拦的图由 results.js 的 canOpenDetail 挡掉）。
    assert "onDetail:" in text
    # 高级模式与每一个回填字段都必须落到具体控件上，不能只切模式不给参数。
    assert "reuseDetail" in text
    # 作品墙「复用参数」（#75）：`?reuse_work=` 走同一套回填，提示词隐藏时不回填。
    assert "/js/work-detail.js" in text
    assert "reuseWorkId" in text
    assert "workReuseValues" in text
    assert "workDetail" in text
    assert "reuse_work" in text
    for field in (
        "mode", "prompt", "model", "negativePrompt", "customWidth", "customHeight",
        "seed", "steps", "cfg", "denoise", "samplerName", "scheduler",
    ):
        assert "values." + field in text, field
    assert "已回填参数" in text
    # 同一组红线：页面不构造 img.src，也不引用图片端点。
    assert "img.src" not in text
    assert "/images/" not in text


# ---- #70：样式层与全局导航 ----

THEME_CSS = STATIC_DIR / "theme.css"
FRONTEND_DOC = Path(__file__).resolve().parents[1] / "docs" / "frontend-style.md"


def test_theme_stylesheet_is_the_only_style_source() -> None:
    """AC：变量与四类组件只有 `static/theme.css` 一处来源，页面不再各写一份 <style>。

    #76 拆页后首页、文生图、画廊、用户空间、后台各有一个 HTML；这里遍历 `static/*.html`，
    新页面只要 link 同一份样式就会被一起检查。
    """

    assert THEME_CSS.is_file(), "样式层应当落在 static/theme.css（#70）"
    css = THEME_CSS.read_text(encoding="utf-8")
    for token in ("--color-", "--space-", "--radius-", "--font-size-"):
        assert token in css, token
    # 四类组件：按钮 / 卡片 / 表单 / 对话框（各自是一条顶层选择器）。
    for component in (".btn", ".card", ".form", ".dialog"):
        assert f"\n{component}" in css, component

    for page in sorted(STATIC_DIR.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        assert '<link rel="stylesheet" href="/theme.css">' in text, page.name
        assert "<style" not in text, page.name
        assert 'style="' not in text, page.name


def test_pages_use_the_shared_button_form_card_and_dialog_components() -> None:
    """AC：现有页面换成组件类而不是各写一份规则；布局保持原样。"""

    index = INDEX_HTML.read_text(encoding="utf-8")
    space = SPACE_HTML.read_text(encoding="utf-8")
    admin = ADMIN_HTML.read_text(encoding="utf-8")

    for text, name in ((index, "index.html"), (space, "space.html"), (admin, "admin.html")):
        assert 'class="btn' in text, name
        assert 'class="dialog' in text, name
    assert 'class="form form--wide"' in index
    assert 'class="form form--stack"' in index
    assert 'class="form"' in space
    # 卡片组件至少落在文生图页的改写面板与管理页的表格容器上。
    assert 'class="card' in index
    assert 'class="card' in admin


SITE_NAV_HARNESS = """
const [, , moduleUrl] = process.argv;
const { navItems, SITE_NAV } = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  configured: SITE_NAV.map((item) => item.label),
  admin: navItems({ nickname: '老板', email: 'boss@example.com', role: 'admin', status: 'active' }),
  user: navItems({ nickname: '小明', email: 'a@b.c', role: 'user', status: 'active' }),
  guest: navItems(null),
}));
"""


@requires_node
def test_nav_lists_the_current_items_and_the_gallery_entry_links_to_the_page(
    tmp_path: Path,
) -> None:
    """#76 / #108 / #122：站点六项由一份配置产出；后台项只对管理员出现，
    其余五项（含词库）人人可见。"""

    rendered = _run_harness(SITE_NAV_HARNESS, NAV_JS, tmp_path)
    assert rendered["configured"] == SITE_NAV_LABELS

    # 管理员看到六项；普通用户与游客看不到后台，但看得到词库（#108）。
    assert [item["label"] for item in rendered["admin"][:6]] == rendered["configured"]
    for group in ("user", "guest"):
        items = rendered[group]
        assert [item["label"] for item in items[:5]] == rendered["configured"][:5]
        assert [item["href"] for item in items[:5]] == SITE_NAV_HREFS[:5]
        assert all("后台" not in item["label"] for item in items)
    for group in ("admin", "user", "guest"):
        items = rendered[group]
        gallery = items[2]
        assert gallery["kind"] == "link"
        assert gallery["href"] == "/gallery.html"

    # 导航里没有死链：每个 href 在 static/ 里都有对应文件。
    hrefs = {
        item["href"]
        for group in ("admin", "user", "guest")
        for item in rendered[group]
        if "href" in item
    }
    assert "/gallery.html" in hrefs
    assert "/admin.html" in hrefs  # 只来自管理员那一组
    for href in hrefs:
        target = STATIC_DIR / ("home.html" if href == "/" else href.lstrip("/"))
        assert target.is_file(), href


NAV_RENDER_HARNESS = """
const [, , moduleUrl] = process.argv;
const { renderNav } = await import(moduleUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    title: '',
    href: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
renderNav(container, { user: null, unread: 0, onLogin() {}, onLogout() {} }, doc);
process.stdout.write(JSON.stringify(container.children.map((child) => ({
  tag: child.tag,
  text: child.textContent,
  href: child.href || null,
  className: child.className,
  title: child.title,
}))));
"""


@requires_node
def test_gallery_nav_entry_renders_as_a_link(tmp_path: Path) -> None:
    """#73 / #76 / #108：游客的五项站点导航都渲染成真链接，画廊项指向 /gallery.html。"""

    rendered = _run_harness(NAV_RENDER_HARNESS, NAV_JS, tmp_path)
    assert [item["tag"] for item in rendered] == ["a", "a", "a", "a", "a", "button"]
    gallery = rendered[2]
    assert gallery["text"] == "画廊"
    assert gallery["href"] == "/gallery.html"
    assert all((item["href"] or "") != "/admin.html" for item in rendered)


COMPONENT_CLASS_HARNESS = """
const [, , galleryUrl, resultsUrl] = process.argv;
const gallery = await import(galleryUrl);
const results = await import(resultsUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    className: '',
    textContent: '',
    hidden: false,
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag), createTextNode: (text) => ({ text }) };
const image = {
  id: 7,
  url: '/api/images/7',
  download_url: '/api/images/7/download',
  created_at: '2026-12-10T09:05:00',
  width: 1024,
  height: 1024,
  model_name: 'Anima_base-v1.0',
  favorited: false,
};

const grid = makeNode('div');
gallery.renderGallery([image], grid, { onFavorite() {}, onDetail() {}, onDelete() {} }, doc);
const resultsGrid = makeNode('div');
results.renderImages({
  task_id: 't',
  status: 'completed',
  queue_position: 0,
  images: [{
    id: 8,
    ordinal: 0,
    url: '/api/images/8',
    download_url: '/api/images/8/download',
    blocked: false,
  }],
}, resultsGrid, doc, { onDetail() {} });

process.stdout.write(JSON.stringify({
  galleryCard: grid.children[0].className,
  galleryButtons: grid.children[0].children
    .filter((child) => child.tag === 'button').map((child) => child.className),
  resultCard: resultsGrid.children[0].className,
  resultButtons: resultsGrid.children[0].children
    .filter((child) => child.tag === 'button').map((child) => child.className),
}));
"""


@requires_node
def test_js_built_cards_and_buttons_carry_the_shared_component_classes(
    tmp_path: Path,
) -> None:
    """四类组件不只 HTML 用：JS 生成的卡片与按钮也挂同一套类，避免各画一套。"""

    rendered = _run_harness(
        COMPONENT_CLASS_HARNESS, GALLERY_JS, tmp_path, RESULTS_JS.as_uri()
    )
    assert "card" in rendered["galleryCard"]
    assert rendered["galleryButtons"] and all(
        "btn" in className for className in rendered["galleryButtons"]
    )
    assert "card" in rendered["resultCard"]
    assert rendered["resultButtons"] and all(
        "btn" in className for className in rendered["resultButtons"]
    )


def test_frontend_usage_doc_documents_variables_and_the_four_components() -> None:
    """AC：一份最小用法说明，够后面几张票直接抄。"""

    assert FRONTEND_DOC.is_file(), "最小用法说明应当落在 docs/frontend-style.md（#70）"
    text = FRONTEND_DOC.read_text(encoding="utf-8")
    for token in (
        "/theme.css",
        "--color-",
        "--space-",
        "--radius-",
        "--font-size-",
        ".btn",
        ".card",
        ".form",
        ".form--stack",
        ".dialog",
        "画廊",
        "后台",
    ):
        assert token in text, token


SUBMISSION_PURE_HARNESS = """
const [, , moduleUrl] = process.argv;
const m = await import(moduleUrl);
process.stdout.write(JSON.stringify({
  labels: ['pending', 'approved', 'rejected', 'withdrawn', 'offline', 'unknown'].map(m.statusLabel),
  withdraw: ['pending', 'approved', 'rejected', 'withdrawn'].map(m.canWithdraw),
  problems: [
    m.submissionProblem('', ''),
    m.submissionProblem('x'.repeat(41), ''),
    m.submissionProblem('ok', 'x'.repeat(301)),
    m.submissionProblem('  晚风  ', '  描述  '),
  ],
  errors: [
    m.submissionErrorText({ code: 'E_SUBMIT_LIMIT', detail: { reason: 'pending' } }),
    m.submissionErrorText({ code: 'E_SUBMIT_LIMIT', detail: { reason: 'approved' } }),
    m.submissionErrorText({ code: 'E_SUBMIT_LIMIT', detail: { reason: 'duplicate' } }),
    m.submissionErrorText({ code: 'E_SUBMIT_LIMIT', detail: { reason: 'locked' } }),
    m.submissionErrorText({ code: 'E_BLOCKED_TEXT', message: '输入内容未通过文本审核' }),
    m.submissionErrorText({ code: 'E_ACCOUNT_FROZEN', message: '账号已被冻结' }),
    m.submissionErrorText({ code: 'E_FORBIDDEN', message: '管理员不能投稿' }),
    m.submissionErrorText({ code: 'E_SUBMIT_LIMIT', detail: { reason: 'attempts' } }),
  ],
  degraded: m.submissionCardView({
    id: 1, title: 't', status: 'pending', text_degraded: true,
  }).degradedText,
  empty: [
    m.emptyText('submissions', false),
    m.emptyText('submissions', true),
    m.emptyText('assets', true),
  ],
}));
"""


@requires_node
def test_submission_text_and_limits_are_stated_once_in_the_module(tmp_path: Path) -> None:
    """AC：投稿状态、被拒后必须改文案、配额原因都翻成可读提示，页面不再自己拼。"""

    if not SUBMISSION_JS.is_file():
        pytest.fail("投稿逻辑应当在可测模块 static/js/submission.js 里（#73）")

    rendered = _run_harness(SUBMISSION_PURE_HARNESS, SUBMISSION_JS, tmp_path)
    assert rendered["labels"] == ["待审", "已上架", "已拒绝", "已撤回", "已下架", "unknown"]
    assert rendered["withdraw"] == [True, False, False, False]
    assert rendered["problems"][0] and "标题" in rendered["problems"][0]
    assert rendered["problems"][1] and "40" in rendered["problems"][1]
    assert rendered["problems"][2] and "300" in rendered["problems"][2]
    assert rendered["problems"][3] == ""
    for text in rendered["errors"]:
        assert text
    assert "待审" in rendered["errors"][0]
    assert "上架" in rendered["errors"][1]
    assert "已经投过" in rendered["errors"][2]
    assert "3 次" in rendered["errors"][3]
    assert "审核" in rendered["errors"][4]
    assert "冻结" in rendered["errors"][5]
    assert "管理员" in rendered["errors"][6]
    assert "次数" in rendered["errors"][7]
    assert "云端复核" in rendered["degraded"]
    assert "登录" in rendered["empty"][0]
    assert "资产" in rendered["empty"][2]


SUBMISSION_RENDER_HARNESS = """
const [, , moduleUrl, payloadJson] = process.argv;
const m = await import(moduleUrl);
const payload = JSON.parse(payloadJson);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    src: '',
    alt: '',
    loading: '',
    type: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
m.renderSubmissionCards(payload.items, container, {
  onWithdraw(id) { container.withdrawn = id; },
}, doc);

const assetContainer = makeNode('div');
m.renderAssetChoices(payload.assets, assetContainer, {
  onPick(id) { assetContainer.picked = id; },
}, doc);

process.stdout.write(JSON.stringify({
  cards: container.children.map((card) => ({
    className: card.className,
    image: card.children[0].src,
    title: card.children[1].textContent,
    texts: card.children.map((child) => child.textContent),
    buttons: card.children
      .filter((child) => child.tag === 'button')
      .map((child) => child.textContent),
  })),
  assets: assetContainer.children.map((card) => ({
    className: card.className,
    image: card.children[0].src,
    button: card.children[1].textContent,
  })),
}));
"""


@requires_node
def test_submission_cards_show_status_reason_and_only_pending_can_withdraw(
    tmp_path: Path,
) -> None:
    """AC：我的投稿列出状态；只有 pending 有撤回按钮；降级与拒绝原因可见。"""

    payload = {
        "items": [
            {
                "id": 1,
                "title": "晚风里的图书馆",
                "description": "一张安静的插画",
                "status": "pending",
                "attempt_no": 1,
                "url": "/api/images/1",
                "text_degraded": False,
            },
            {
                "id": 2,
                "title": "第二次投稿",
                "description": "",
                "status": "rejected",
                "attempt_no": 2,
                "url": "/api/images/2",
                "reason": "构图不合适",
                "text_degraded": True,
            },
            {
                "id": 3,
                "title": "被下架的作品",
                "status": "offline",
                "attempt_no": 1,
                "url": "/api/images/3",
                "reason": "版权问题",
                "text_degraded": False,
            },
        ],
        "assets": [{"id": 7, "url": "/api/images/7"}],
    }
    rendered = _run_harness(
        SUBMISSION_RENDER_HARNESS, SUBMISSION_JS, tmp_path, json.dumps(payload)
    )

    pending, rejected, offline = rendered["cards"]
    assert "card" in pending["className"]
    assert "gallery-card" in pending["className"]
    assert pending["image"] == "/api/images/1"
    assert pending["title"] == "晚风里的图书馆"
    assert any("待审" in text for text in pending["texts"])
    assert pending["buttons"] == ["撤回"]

    assert rejected["title"] == "第二次投稿"
    assert any("已拒绝" in text for text in rejected["texts"])
    assert any("第 2 次" in text for text in rejected["texts"])
    assert any("构图不合适" in text for text in rejected["texts"])
    assert any("云端复核" in text for text in rejected["texts"])
    assert rejected["buttons"] == []

    assert any("已下架" in text for text in offline["texts"])
    assert any("下架原因" in text and "版权问题" in text for text in offline["texts"])
    assert offline["buttons"] == []

    asset = rendered["assets"][0]
    assert "card" in asset["className"]
    assert "gallery-card" in asset["className"]
    assert asset["image"] == "/api/images/7"
    assert asset["button"] == "投稿这张"


def test_gallery_page_wires_the_submission_module_and_shared_components() -> None:
    """AC：画廊页存在；从资产投稿、我的投稿、撤回都在页面上接线，不另写一套样式。"""

    assert GALLERY_HTML.is_file(), "画廊页应当由 #73 建出来：static/gallery.html"
    text = GALLERY_HTML.read_text(encoding="utf-8")
    for element in (
        'id="site-nav"',
        'id="submission-list"',
        'id="asset-list"',
        'id="submit-dialog"',
        'id="submit-form"',
        'id="submit-title"',
        'id="submit-description"',
        'id="submit-hide-prompt"',
        'id="submit-confirm"',
        # 作品墙与详情弹窗（#74 / #75）：列表、分页、弹窗容器都要在页面上。
        'id="work-wall"',
        'id="work-wall-pager"',
        'id="work-prev"',
        'id="work-next"',
        'id="work-page"',
        'id="work-detail-dialog"',
    ):
        assert element in text, element
    assert '/theme.css' in text
    assert '/js/api.js' in text
    assert '/js/nav.js' in text
    assert '/js/submission.js' in text
    assert '/js/works.js' in text
    assert '/js/work-detail.js' in text
    assert 'workPageRange' in text
    assert 'class="dialog"' in text
    assert 'class="form form--stack"' in text
    assert 'class="btn' in text
    assert "通过审批后不能改回" in text
    assert "innerHTML" not in SUBMISSION_JS.read_text(encoding="utf-8")
    # #96：投稿请求体传的是 asset 行主键（卡片 `asset_id`），不是卡片的 `id`（图片 id）。
    assert "asset_id: selectedAsset.asset_id" in text
    assert "asset_id: selectedAsset.id" not in text
    assert "'正在为资产 #' + selectedAsset.asset_id" in text


# ---- #74：作品墙（works.js）与管理员审批（review.js） ----

WORKS_HARNESS = """
const [, , moduleUrl, worksJson] = process.argv;
const works = await import(moduleUrl);
const items = JSON.parse(worksJson);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    src: '',
    alt: '',
    href: '',
    hidden: false,
    loading: '',
    disabled: false,
    title: '',
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
const opened = [];
works.renderWorkWall(items, container, { onOpen: (id) => opened.push(id) }, doc);

const event = { stopped: false, stopPropagation() { this.stopped = true; } };
// 点整张卡片（#75）→ 打开这件作品；再点「查看详情」按钮 → 同一个入口、不冒泡重复触发。
container.children[1].listeners.click[0](event);
const cardClick = opened.slice();
const detailButton = container.children[1].children.find((child) => child.tag === 'button');
detailButton.listeners.click[0](event);

process.stdout.write(JSON.stringify({
  cards: items.map(works.workCardView),
  canOpen: items.map(works.canOpenWork),
  rendered: container.children.map((figure) => {
    const img = figure.children.find((child) => child.tag === 'img');
    const caption = figure.children.find((child) => child.tag === 'figcaption');
    const meta = figure.children.find((child) => child.tag === 'p');
    return {
      className: figure.className,
      src: img ? img.src : null,
      alt: img ? img.alt : null,
      title: caption ? caption.textContent : null,
      meta: meta ? meta.textContent : null,
      links: figure.children.filter((child) => child.tag === 'a').length,
      buttons: figure.children.filter((child) => child.tag === 'button').length,
      clickable: (figure.listeners.click || []).length > 0,
    };
  }),
  cardClick: cardClick,
  afterButton: opened,
  eventStopped: event.stopped,
  empty: works.workWallEmptyMessage(),
  pageRange: [
    works.workPageRange({ total: 0, page: 1, page_size: 20 }),
    works.workPageRange({ total: 41, page: 2, page_size: 20 }),
    works.workPageRange({ total: 40, page: 3, page_size: 20 }),
    works.workPageRange({}),
  ].map((range) => [range.page, range.pages, range.hasPrev, range.hasNext]),
  fallback: [
    works.workWallFallbackPage({ total: 20, page: 2, page_size: 20, works: [] }, 2),
    works.workWallFallbackPage({ total: 20, page: 1, page_size: 20, works: [items[0]] }, 1),
    works.workWallFallbackPage({ total: 0, page: 1, page_size: 20, works: [] }, 1),
  ],
  status: [
    works.workWallStatusText({ total: 0, page: 1, page_size: 20, works: [] }),
    works.workWallStatusText({ total: 20, page: 1, page_size: 20, works: [] }),
    works.workWallStatusText({ total: 20, page: 1, page_size: 20, works: [items[0]] }),
  ],
}));
"""


def _work(
    work_id: int,
    *,
    title: str = "晚风里的图书馆",
    author: str = "小明",
    image_url: str | None = None,
) -> dict[str, Any]:
    return {
        "id": work_id,
        "title": title,
        "author_nickname": author,
        "image_url": image_url or f"/api/works/{work_id}/image",
        "width": 1024,
        "height": 768,
        "approved_at": "2026-12-10T09:05:00",
    }


@requires_node
def test_work_wall_uses_the_works_own_image_url_and_has_no_download(
    tmp_path: Path,
) -> None:
    """AC：作品墙用后端给的作品副本地址；公开面没有下载 / 收藏入口。"""

    if not WORKS_JS.is_file():
        pytest.fail("作品墙应当在可测模块 static/js/works.js 里（#74）")

    rendered = _run_harness(
        WORKS_HARNESS, WORKS_JS, tmp_path, json.dumps([_work(7), _work(8, author="已注销")])
    )
    cards = rendered["cards"]

    assert cards[0]["src"] == "/api/works/7/image"
    assert cards[0]["title"] == "晚风里的图书馆"
    assert cards[0]["author"] == "小明"
    assert cards[1]["author"] == "已注销"
    # 时间按浏览器时区展示（与其它列表同一口径），标题行专门放作品名。
    local = datetime.fromisoformat("2026-12-10T09:05:00+00:00").astimezone()
    assert "· 小明" in cards[0]["caption"]
    assert "1024×768" in cards[0]["caption"]
    assert local.strftime("%Y-%m-%d %H:%M") in cards[0]["caption"]

    assert rendered["rendered"][0] == {
        "className": "card gallery-card work-card",
        "src": "/api/works/7/image",
        "alt": "作品 7",
        "title": "晚风里的图书馆",
        "meta": local.strftime("%Y-%m-%d %H:%M") + " · 小明 · 1024×768",
        "links": 0,
        "buttons": 1,
        "clickable": True,
    }
    # 下载 / 收藏都不在公开面：卡片上只有「查看详情」这一个按钮。
    assert "作品" in rendered["empty"]
    # 卡片与按钮打开同一件作品（#75）：点卡片 → 8；再点按钮 → 8，且按钮不把点击冒泡回卡片。
    assert rendered["cardClick"] == [8]
    assert rendered["afterButton"] == [8, 8]
    assert rendered["eventStopped"] is True
    assert rendered["canOpen"] == [True, True]
    # AC：分页由后端给 total / page_size，页码夹在 1..pages；越界页码不画成空页。
    assert rendered["pageRange"] == [
        [1, 1, False, False],
        [2, 3, True, True],
        [2, 2, True, False],
        [1, 1, False, False],
    ]
    # AC：最后一页被下架掏空 / 页码越界 → 重取被夹紧后的页；空墙与空页的文案分开。
    assert rendered["fallback"] == [1, None, None]
    assert rendered["status"] == [
        rendered["empty"],
        "这一页暂时没有作品。",
        "",
    ]


# ---- #75：作品详情弹窗（work-detail.js）的字段、隐藏提示词与复用参数 ----

WORK_DETAIL_HARNESS = """
const [, , moduleUrl] = process.argv;
const module = await import(moduleUrl);

const work = {
  id: 7,
  title: '晚风里的图书馆',
  description: '傍晚的阅览室。',
  author_nickname: '小明',
  hide_prompt: false,
  model: 'sdxl_base',
  model_name: 'SDXL Base 1.0',
  positive_prompt: 'evening library',
  negative_prompt: 'nsfw',
  steps: 25,
  cfg: 6.5,
  sampler: 'dpmpp_2m',
  scheduler: 'karras',
  denoise: 0.55,
  seed: 42,
  width: 1024,
  height: 768,
  source_created_at: '2026-12-10T08:55:00',
  approved_at: '2026-12-10T09:05:00',
  is_owner: false,
  image_url: '/api/works/7/image',
};
const hidden = {
  ...work,
  id: 8,
  hide_prompt: true,
  positive_prompt: null,
  negative_prompt: null,
};

process.stdout.write(JSON.stringify({
  meta: module.workMetaRows(work),
  hiddenMeta: module.workMetaRows(hidden),
  prompts: [
    module.workPromptText(work),
    module.workPromptText({ ...work, positive_prompt: null, negative_prompt: null }),
    module.workPromptText(hidden),
  ],
  reuse: module.workReuseValues(work),
  hiddenReuse: module.workReuseValues(hidden),
  hiddenText: module.hiddenPromptText(),
  ids: [
    '?reuse_work=12',
    '?reuse=3&reuse_work=12',
    '?reuse_work=0',
    '?reuse_work=abc',
    '?reuse=3',
    '',
  ].map(module.reuseWorkId),
  errorTexts: [404, 401, 403, 500].map((status) => module.workDetailErrorText({ status })),
  renders: {
    guest: renderFor(work, false),
    owner: renderFor({ ...work, is_owner: true }, false),
    admin: renderFor(work, true),
    hidden: renderFor(hidden, false),
  },
}));

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    src: '',
    alt: '',
    hidden: false,
    disabled: false,
    value: '',
    attributes: {},
    listeners: {},
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

function renderFor(work, isAdmin) {
  const doc = { createElement: (tag) => makeNode(tag) };
  const els = {
    img: makeNode('img'),
    title: makeNode('h2'),
    description: makeNode('p'),
    meta: makeNode('dl'),
    reuse: makeNode('button'),
    offline: makeNode('button'),
    force: makeNode('button'),
    reasonBox: makeNode('div'),
    reasonInput: makeNode('input'),
    status: makeNode('p'),
  };
  module.renderWorkDetail(work, els, { doc: doc, isAdmin: () => isAdmin });
  return {
    imgSrc: els.img.src,
    title: els.title.textContent,
    description: els.description.textContent,
    descriptionHidden: els.description.hidden,
    metaRows: els.meta.children.length,
    reuseDisabled: els.reuse.disabled,
    offlineHidden: els.offline.hidden,
    forceHidden: els.force.hidden,
    status: els.status.textContent,
  };
}
"""


def _work_detail(tmp_path: Path) -> dict[str, Any]:
    if not WORK_DETAIL_JS.is_file():
        pytest.fail("作品详情应当在可测模块 static/js/work-detail.js 里（#75）")
    return _run_harness(WORK_DETAIL_HARNESS, WORK_DETAIL_JS, tmp_path)


@requires_node
def test_work_detail_shows_public_metadata_and_respects_hidden_prompts(
    tmp_path: Path,
) -> None:
    """AC：详情显示作者 / 标题 / 描述 / 模型与采样参数 / 尺寸 / seed / 时间；提示词按隐藏标记。"""

    rendered = _work_detail(tmp_path)
    meta = {row["label"]: row["value"] for row in rendered["meta"]}

    for field in ("作者", "模型", "尺寸", "步数", "CFG", "采样器", "调度器", "降噪", "种子"):
        assert field in meta, field
    for field in ("生成时间", "通过时间", "正向提示词", "负向提示词"):
        assert field in meta, field
    assert meta["作者"] == "小明"
    assert meta["模型"] == "SDXL Base 1.0"
    assert meta["尺寸"] == "1024×768"
    assert meta["步数"] == "25"
    assert meta["CFG"] == "6.5"
    assert meta["采样器"] == "dpmpp_2m"
    assert meta["调度器"] == "karras"
    assert meta["降噪"] == "0.55"
    assert meta["种子"] == "42"
    assert meta["正向提示词"] == "evening library"
    assert meta["负向提示词"] == "nsfw"

    hidden = {row["label"]: row["value"] for row in rendered["hiddenMeta"]}
    assert hidden["正向提示词"] == rendered["hiddenText"]
    assert hidden["负向提示词"] == rendered["hiddenText"]
    assert rendered["hiddenText"] == "作者未公开参数"
    # 隐藏（作者选择不公开）与公开但为空是两件事：一个给说明，一个给「（无）」。
    public_empty, withheld = rendered["prompts"][1], rendered["prompts"][2]
    assert public_empty["withheld"] is False and public_empty["positive"] == ""
    assert withheld["withheld"] is True
    assert withheld["positive"] == rendered["hiddenText"]
    # 隐藏的是提示词，不是元数据：其余字段照常显示。
    assert hidden["模型"] == "SDXL Base 1.0"
    assert hidden["种子"] == "42"

    # 弹窗渲染（#75）：游客没有下架入口；作者只有「下架作品」；管理员多一个「强制下架」。
    guest = rendered["renders"]["guest"]
    assert guest["imgSrc"] == "/api/works/7/image"
    assert guest["title"] == "晚风里的图书馆"
    assert guest["description"] == "傍晚的阅览室。"
    assert guest["descriptionHidden"] is False
    assert guest["metaRows"] == 13 * 2
    assert guest["reuseDisabled"] is False
    assert guest["offlineHidden"] is True
    assert guest["forceHidden"] is True
    assert guest["status"] == ""

    owner = rendered["renders"]["owner"]
    assert owner["offlineHidden"] is False
    assert owner["forceHidden"] is True

    admin = rendered["renders"]["admin"]
    assert admin["offlineHidden"] is True
    assert admin["forceHidden"] is False

    # AC：提示词隐藏时复用按钮置灰并提示「作者未公开参数」。
    hidden_render = rendered["renders"]["hidden"]
    assert hidden_render["reuseDisabled"] is True
    assert "作者未公开参数" in hidden_render["status"]


@requires_node
def test_work_detail_reuse_fills_advanced_params_but_not_hidden_prompts(
    tmp_path: Path,
) -> None:
    """AC：复用参数回填高级模式；隐藏提示词的作品不回填提示词，但其余参数照常回填。"""

    rendered = _work_detail(tmp_path)
    assert rendered["reuse"] == {
        "mode": "advanced",
        "prompt": "evening library",
        "model": "sdxl_base",
        "negativePrompt": "nsfw",
        "customSize": True,
        "customWidth": "1024",
        "customHeight": "768",
        "seed": "42",
        "steps": "25",
        "cfg": "6.5",
        "denoise": "0.55",
        "samplerName": "dpmpp_2m",
        "scheduler": "karras",
    }
    hidden_reuse = rendered["hiddenReuse"]
    assert hidden_reuse["prompt"] == ""
    assert hidden_reuse["negativePrompt"] == ""
    assert hidden_reuse["seed"] == "42"
    assert hidden_reuse["model"] == "sdxl_base"
    assert hidden_reuse["customWidth"] == "1024"

    # `?reuse_work=` 只认正整数作品 id；`?reuse=` 是图片详情的老参数，别混用。
    assert rendered["ids"] == [12, 12, None, None, None, None]
    # 下架后详情按 404 处理，页面给一句可读的说明，不是空白弹窗。
    assert "下架" in rendered["errorTexts"][0]
    assert "登录" in rendered["errorTexts"][1]
    assert "权限" in rendered["errorTexts"][2]


MOUNT_WORK_DETAIL_HARNESS = """
const [, , moduleUrl] = process.argv;
const module = await import(moduleUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    src: '',
    alt: '',
    title: '',
    hidden: false,
    disabled: false,
    value: '',
    open: false,
    listeners: {},
    attributes: {},
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
    focus() {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const dialog = makeNode('dialog');
dialog.showModal = function () { this.open = true; };
dialog.close = function () { this.open = false; };

const calls = [];
const base = {
  id: 7,
  title: '晚风里的图书馆',
  description: '',
  author_nickname: '小明',
  hide_prompt: false,
  model: 'sdxl_base',
  model_name: 'SDXL Base 1.0',
  positive_prompt: 'evening library',
  negative_prompt: 'nsfw',
  steps: 25,
  cfg: 6.5,
  sampler: 'dpmpp_2m',
  scheduler: 'karras',
  denoise: 1,
  seed: 42,
  width: 1024,
  height: 768,
  source_created_at: '2026-12-10T08:55:00',
  approved_at: '2026-12-10T09:05:00',
  is_owner: true,
  image_url: '/api/works/7/image',
};

let adminMode = false;
const mounted = module.mountWorkDetailDialog(dialog, {
  doc,
  loadDetail: async (id) => ({ ...base, id, is_owner: id !== 8 }),
  offline: async (id) => {
    calls.push(['offline', id]);
    return { ...base, id };
  },
  forceOffline: async (id, reason) => {
    calls.push(['force', id, reason]);
    return { ...base, id, is_owner: false };
  },
  isAdmin: () => adminMode,
  confirmOffline: () => true,
  onReuse: () => calls.push(['reuse']),
  onOffline: (work) => calls.push(['offlined', work.id]),
});

await mounted.open(7);
const owner = {
  imgHidden: mounted.elements.img.hidden,
  title: mounted.elements.title.textContent,
  offlineHidden: mounted.elements.offline.hidden,
  forceHidden: mounted.elements.force.hidden,
  reuseDisabled: mounted.elements.reuse.disabled,
};
// AC：复用 → 关窗并通知页面。
await mounted.elements.reuse.listeners.click[0]();

// AC：管理员强制下架必须填理由（空理由不发请求）。
adminMode = true;
await mounted.open(8);
mounted.elements.force.listeners.click[0]();
const reasonBoxShown = mounted.elements.reasonBox.hidden === false;
await mounted.elements.reasonConfirm.listeners.click[0]();
const blankStatus = mounted.elements.status.textContent;
const blankStatusClass = mounted.elements.status.className;
const blankStatusRole = mounted.elements.status.attributes.role;
mounted.elements.reasonInput.value = '  涉及版权  ';
await mounted.elements.reasonConfirm.listeners.click[0]();
const forcedStatus = mounted.elements.status.textContent;

// AC：作者自行下架，确认后立即发请求并刷新页面列表。
adminMode = false;
await mounted.open(9);
await mounted.elements.offline.listeners.click[0]();
const offlineStatus = mounted.elements.status.textContent;

process.stdout.write(JSON.stringify({
  owner,
  reasonBoxShown,
  blankStatus,
  blankStatusClass,
  blankStatusRole,
  forcedStatus,
  reasonBoxHidden: mounted.elements.reasonBox.hidden,
  offlineStatus,
  offlineStatusClass: mounted.elements.status.className,
  statusRole: mounted.elements.status.attributes.role,
  dialogClosed: dialog.open === false,
  calls,
}));
"""


@requires_node
def test_work_detail_mount_acts_on_offline_and_reuse(tmp_path: Path) -> None:
    """AC：复用 / 作者下架 / 管理员强制下架都在同一个弹窗里，理由必填且真的传给 API。"""

    rendered = _run_harness(MOUNT_WORK_DETAIL_HARNESS, WORK_DETAIL_JS, tmp_path)
    owner = rendered["owner"]
    assert owner["imgHidden"] is False
    assert owner["title"] == "晚风里的图书馆"
    assert owner["offlineHidden"] is False
    assert owner["forceHidden"] is True
    assert owner["reuseDisabled"] is False
    # 强制下架：先展开理由输入框；空理由只给提示、不发请求；填了才发，且去掉首尾空白。
    assert rendered["reasonBoxShown"] is True
    assert "必须填写理由" in rendered["blankStatus"]
    # #77：校验失败是错误语气；成功下架回到普通提示；状态位带 role。
    assert rendered["blankStatusClass"] == "bad"
    assert rendered["blankStatusRole"] == "alert"
    assert "已强制下架" in rendered["forcedStatus"]
    assert rendered["reasonBoxHidden"] is True
    assert "已下架" in rendered["offlineStatus"]
    assert rendered["offlineStatusClass"] == "ok"
    assert rendered["statusRole"] == "status"
    assert rendered["calls"] == [
        ["reuse"],
        ["force", 8, "涉及版权"],
        ["offlined", 8],
        ["offline", 9],
        ["offlined", 9],
    ]


REVIEW_HARNESS = """
const [, , moduleUrl, formatUrl, payloadJson] = process.argv;
const review = await import(moduleUrl);
const { formatTime } = await import(formatUrl);
const payload = JSON.parse(payloadJson);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    src: '',
    alt: '',
    hidden: false,
    listeners: {},
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
  };
}

const doc = { createElement: (tag) => makeNode(tag) };
const container = makeNode('div');
const opened = [];
review.renderReviewCards(payload.items, container, {
  onOpen(id) { opened.push(id); },
}, doc);
// 点第一张的「审阅」：模块只报告 id，取详情由页面做。
const firstButton = container.children[0].children.find(
  (child) => child.tag === 'button'
);
firstButton.listeners.click.forEach((fn) => fn());

const els = { image: makeNode('img'), meta: makeNode('dl'), status: makeNode('p') };
review.renderReviewDetail(payload.items[0], els, doc);
const hiddenEls = { image: makeNode('img'), meta: makeNode('dl'), status: makeNode('p') };
review.renderReviewDetail(payload.items[1], hiddenEls, doc);

process.stdout.write(JSON.stringify({
  problems: [
    review.rejectReasonProblem(''),
    review.rejectReasonProblem('   '),
    review.rejectReasonProblem('x'.repeat(201)),
    review.rejectReasonProblem('  构图不合适  '),
  ],
  cards: container.children.map((card) => {
    const img = card.children.find((child) => child.tag === 'img');
    const caption = card.children.find((child) => child.tag === 'figcaption');
    return {
      className: card.className,
      src: img ? img.src : null,
      title: caption ? caption.textContent : null,
      texts: card.children.map((child) => child.textContent),
      button: card.children.filter((child) => child.tag === 'button').map((b) => b.textContent),
    };
  }),
  opened,
  rows: els.meta.children.map((child) => child.textContent),
  hiddenRows: hiddenEls.meta.children.map((child) => child.textContent),
  status: els.status.textContent,
  hiddenStatus: hiddenEls.status.textContent,
  detailImage: els.image.src,
  detailImageHidden: els.image.hidden === true,
  hiddenImageHidden: hiddenEls.image.hidden === true,
  time: formatTime(payload.items[0].source_created_at),
}));
"""


def _review_payload() -> dict[str, Any]:
    return {
        "items": [
            {
                "id": 31,
                "status": "pending",
                "author_nickname": "小明",
                "title": "晚风里的图书馆",
                "description": "一张安静的插画",
                "hide_prompt": False,
                "attempt_no": 1,
                "text_degraded": True,
                "image_url": "/api/admin/submissions/31/image",
                "created_at": "2026-12-12T10:00:00",
                "reviewed_at": None,
                "reason": None,
                "work_id": None,
                "model": "Anima_base-v1.0",
                "model_name": "Anima_base-v1.0",
                "prompt": "masterpiece, 1girl, library",
                "negative_prompt": "worst quality",
                "steps": 25,
                "cfg": 4.5,
                "sampler": "euler_ancestral",
                "scheduler": "normal",
                "denoise": 1.0,
                "seed": 42,
                "width": 1024,
                "height": 768,
                "source_created_at": "2026-12-12T09:00:00",
            },
            {
                "id": 32,
                "status": "pending",
                "author_nickname": "小红",
                "title": "隐藏参数的图",
                "description": None,
                "hide_prompt": True,
                "attempt_no": 2,
                "text_degraded": False,
                "image_url": None,
                "created_at": "2026-12-12T11:00:00",
                "reviewed_at": None,
                "reason": None,
                "work_id": None,
                "model": "Anima_base-v1.0",
                "model_name": "Anima_base-v1.0",
                "prompt": None,
                "negative_prompt": None,
                "steps": 25,
                "cfg": 4.5,
                "sampler": "euler_ancestral",
                "scheduler": "normal",
                "denoise": 1.0,
                "seed": 43,
                "width": 1024,
                "height": 1024,
                "source_created_at": "2026-12-12T10:30:00",
            },
        ]
    }


@requires_node
def test_review_module_validates_reason_and_renders_the_snapshot(tmp_path: Path) -> None:
    """AC：理由必填且 ≤200；审阅详情展示快照、降级提示与隐藏提示词。"""

    if not REVIEW_JS.is_file():
        pytest.fail("管理员审批的渲染逻辑应当在可测模块 static/js/review.js 里（#74）")

    rendered = _run_harness(
        REVIEW_HARNESS, REVIEW_JS, tmp_path, FORMAT_JS.as_uri(), json.dumps(_review_payload())
    )

    assert rendered["problems"][0] != ""
    assert rendered["problems"][1] != ""
    assert "200" in rendered["problems"][2]
    assert rendered["problems"][3] == ""

    card = rendered["cards"][0]
    assert "card" in card["className"]
    assert "gallery-card" in card["className"]
    assert card["src"] == "/api/admin/submissions/31/image"
    assert card["title"] == "晚风里的图书馆"
    assert any("云端复核" in text for text in card["texts"])
    assert card["button"] == ["审阅"]
    assert rendered["opened"] == [31]

    rows = rendered["rows"]
    assert rows[:4] == ["作者", "小明", "标题", "晚风里的图书馆"]
    for label in (
        "描述",
        "模型",
        "尺寸",
        "步数",
        "CFG",
        "采样器",
        "调度器",
        "降噪",
        "种子",
        "正向提示词",
        "负向提示词",
        "生成时间",
    ):
        assert label in rows, label
    assert "masterpiece, 1girl, library" in rows
    assert "worst quality" in rows
    assert "1024×768" in rows
    assert rendered["detailImage"] == "/api/admin/submissions/31/image"
    assert rendered["detailImageHidden"] is False
    assert "云端复核" in rendered["status"]

    # 隐藏提示词：审批面也看不到，明确写出「作者未公开」；没有审阅图时收起图片。
    assert rendered["hiddenRows"].count("作者未公开") == 2
    assert rendered["hiddenImageHidden"] is True


def test_admin_page_wires_the_pending_review_panel() -> None:
    """AC：后台有待审列表、单条详情、审阅图、通过 / 拒绝与理由输入。"""

    text = ADMIN_HTML.read_text(encoding="utf-8")
    for element in (
        "review-panel",
        "review-status",
        "review-list",
        "review-dialog",
        "review-image-slot",
        "review-meta",
        "review-reason",
        "review-error",
        "review-approve",
        "review-reject",
        "review-cancel",
    ):
        assert f'id="{element}"' in text, element
    assert "/js/review.js" in text
    for symbol in (
        "listPendingSubmissions",
        "reviewSubmission",
        "approveSubmission",
        "rejectSubmission",
    ):
        assert symbol in text, symbol
    # 审阅图由模块创建，页面本身不写 <img>；拒绝理由上限 200。
    assert 'maxlength="200"' in text
    assert "<img" not in text.lower()
    assert "img.src" not in text


def test_gallery_page_renders_the_public_work_wall_for_guests() -> None:
    """AC：画廊页最简列表用真数据；游客打开就能看到作品墙。"""

    text = GALLERY_HTML.read_text(encoding="utf-8")
    for element in (
        "work-wall",
        "work-wall-status",
        "work-wall-pager",
        "work-prev",
        "work-next",
        "work-page",
        "work-detail-dialog",
    ):
        assert f'id="{element}"' in text, element
    assert "/js/works.js" in text
    assert "/js/work-detail.js" in text
    assert "listWorks" in text
    assert "renderWorkWall" in text
    assert "workWallStatusText" in text
    assert "workWallFallbackPage" in text
    # 详情弹窗与下架（#75）：模块挂载，页面注入 API 与二次确认文案。
    assert "mountWorkDetailDialog" in text
    assert "workDetail" in text
    assert "offlineWork" in text
    assert "adminOfflineWork" in text
    assert "下架" in text
    # 复用参数回文生图页高级模式：页面只负责跳转，不自己造表单。
    assert "reuse_work" in text
    # 作品墙在登录判断之前加载：游客也要看到（不像投稿区那样 401 后清空）。
    assert text.index("loadWorkWall") < text.index("if (!account)")
    # 作品墙没有下载入口：页面不出现下载按钮的接线。
    assert "下载 PNG" not in text


# ---- #77：全站视觉统一（变量 + 组件 + 状态反馈） ----

CSS_TOKEN = re.compile(r"--([a-z0-9-]+):\s*([^;]+);")
HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b")
RGB_COLOUR = re.compile(r"\brgba?\(")
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def _theme_tokens() -> dict[str, str]:
    """解析 `theme.css` 的 `:root`，返回 `{token: value}`（#77 的唯一视觉来源）。"""

    css = THEME_CSS.read_text(encoding="utf-8")
    root = css.split(":root", 1)[1].split("}", 1)[0]
    return {match.group(1): match.group(2).strip() for match in CSS_TOKEN.finditer(root)}


def _relative_luminance(colour: str) -> float:
    raw = colour.strip().lstrip("#")
    assert len(raw) == 6, f"对比度只按 6 位十六进制算，实际是 {colour!r}"
    channels = [int(raw[index : index + 2], 16) / 255 for index in (0, 2, 4)]

    def linearise(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (linearise(channel) for channel in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(foreground: str, background: str) -> float:
    """WCAG 2.x 相对亮度对比度；测试期望值来自标准公式，不是复述页面里的数字。"""

    first, second = _relative_luminance(foreground), _relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _css_rules() -> list[tuple[str, str]]:
    """把 `theme.css` 解析成 `[(selector, declarations)]`；只取最内层规则，注释先剥掉。"""

    css = CSS_COMMENT.sub("", THEME_CSS.read_text(encoding="utf-8"))
    return [
        (selector.strip(), declarations)
        for selector, declarations in CSS_RULE.findall(css)
        if not selector.strip().startswith("@")
    ]


def _css_rule(selector: str) -> str:
    """一条规则的声明块；选择器必须完全相等（多选择器规则用 `_css_rules` 查）。"""

    for candidate, declarations in _css_rules():
        if candidate == selector:
            return declarations
    pytest.fail(f"theme.css 缺少规则：{selector}")


def test_theme_tokens_cover_the_shared_visual_scale() -> None:
    """AC：间距 / 字号 / 色彩 / 圆角 / 状态反馈都由同一套变量收口（#77）。"""

    tokens = _theme_tokens()

    for token in (
        # 页面与面板
        "color-bg",
        "color-surface",
        "color-surface-soft",
        "color-surface-muted",
        # 文字与状态
        "color-text",
        "color-text-strong",
        "color-text-muted",
        "color-ok",
        "color-danger",
        "color-accent",
        "color-accent-strong",
        "color-on-accent",
        "color-focus",
        "color-danger-strong",
        # 边框 / 阴影 / 圆角
        "color-border",
        "color-border-soft",
        "color-scrim",
        "shadow-sm",
        "shadow-md",
        "radius-sm",
        "radius-md",
        "radius-lg",
        "radius-pill",
        # 间距与字号
        "space-1",
        "space-6",
        "space-page",
        "font-size-xs",
        "font-size-xl",
        "font-size-hero",
        "font-size-code",
        "line-height",
        "line-height-tight",
        "control-padding-y",
        "control-padding-x",
        "chip-padding-y",
        "chip-padding-x",
        "nav-padding-y",
        "nav-padding-x",
    ):
        assert token in tokens, f"theme.css 缺少变量 --{token}"


def test_rules_get_colour_from_tokens_instead_of_hard_coded_values() -> None:
    """AC：只调视觉先改变量；规则里不再散落十六进制 / rgb 颜色（#77）。"""

    css = THEME_CSS.read_text(encoding="utf-8")
    # `:root` 之外的部分才是规则：颜色必须走 var()，否则改一次主题就要全文件搜。
    rules = css.split(":root", 1)[1].split("}", 1)[1]

    assert HEX_COLOUR.search(rules) is None, HEX_COLOUR.findall(rules)
    assert RGB_COLOUR.search(rules) is None, RGB_COLOUR.findall(rules)


def test_text_and_state_colours_meet_wcag_aa() -> None:
    """AC：正文对比度足够；次要文字、状态色、主按钮上的文字都过 AA（4.5:1）。"""

    tokens = _theme_tokens()

    for foreground, background in (
        ("color-text", "color-surface"),
        ("color-text", "color-bg"),
        ("color-text-strong", "color-surface"),
        ("color-text-muted", "color-surface"),
        ("color-text-muted", "color-bg"),
        ("color-accent", "color-surface"),
        ("color-ok", "color-surface"),
        ("color-danger", "color-surface"),
        ("color-on-accent", "color-accent"),
        ("color-on-accent", "color-accent-strong"),
        ("color-on-accent", "color-danger"),
        ("color-on-accent", "color-danger-strong"),
    ):
        ratio = _contrast(tokens[foreground], tokens[background])
        assert ratio >= 4.5, f"--{foreground} 在 --{background} 上只有 {ratio:.2f}:1"


def test_every_page_declares_one_scope_class() -> None:
    """AC：六个页面共用一套变量与组件；页面私有的局部规则挂在各自的 `page-*` 上。"""

    expected = {
        HOME_HTML: "page-home",
        INDEX_HTML: "page-generate",
        GALLERY_HTML: "page-gallery",
        SPACE_HTML: "page-space",
        ADMIN_HTML: "page-admin",
        LEXICON_HTML: "page-lexicon",
    }
    for page, scope in expected.items():
        body = re.search(r"<body class=\"([^\"]*)\"", page.read_text(encoding="utf-8"))
        assert body is not None, page.name
        assert scope in body.group(1).split(), page.name


def test_status_and_error_lines_share_one_accessible_state_contract() -> None:
    """AC：空态 / 加载态 / 错误提示用同一套出口：状态行 `role=status`，错误行 `role=alert`。

    断言按 id 的语义分两档，而不是「有一个 role 就算过」——错误行必须是 alert，
    否则读屏不会打断当前朗读，空态 / 加载态又会用 alert 抢话。
    """

    pattern = re.compile(r"<[^>]*\bid=\"([A-Za-z-]*(?:status|error|msg))\"[^>]*>")
    pages_with_a_state_line = 0
    for page in sorted(STATIC_DIR.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        matches = pattern.findall(text)
        if not matches:
            # 首页是静态入口壳，没有需要回写的状态行；其余页面各有一组。
            continue
        pages_with_a_state_line += 1
        for tag in pattern.finditer(text):
            element = tag.group(0)
            element_id = tag.group(1)
            if element_id.endswith("error"):
                assert 'role="alert"' in element, (page.name, element)
            else:
                assert 'role="status"' in element, (page.name, element)
    assert pages_with_a_state_line >= 4

    css = THEME_CSS.read_text(encoding="utf-8")
    for selector in ('[role="status"]', '[role="alert"]', "[role=\"status\"]:empty"):
        assert selector in css, selector


def test_keyboard_focus_is_visible_on_every_interactive_control() -> None:
    """AC：键盘焦点可见，且不靠浏览器默认（每类控件都落到同一条焦点规则上）。"""

    required = (
        "a:focus-visible",
        ".btn:focus-visible",
        "input:focus-visible",
        "select:focus-visible",
        "textarea:focus-visible",
        '[role="tab"]:focus-visible',
    )
    focus_rules = [
        (selector, declarations)
        for selector, declarations in _css_rules()
        if ":focus-visible" in selector
    ]
    joined = "\n".join(selector for selector, _ in focus_rules)
    for selector in required:
        assert selector in joined, selector
    # 焦点环本身来自变量，颜色不许写死在规则里（任何一条焦点规则兑现即可）。
    assert any("var(--color-focus)" in declarations for _, declarations in focus_rules)


def test_disabled_controls_share_one_visual_state() -> None:
    """AC：禁用态一致——按钮与输入控件都走同一条 `:disabled` 视觉。"""

    button = _css_rule(".btn:disabled")
    assert "cursor: not-allowed" in button
    assert "opacity" in button

    # 输入控件的禁用态是另一条规则，但必须给出同一句「不可用」的视觉。
    disabled_inputs = [
        declarations
        for selector, declarations in _css_rules()
        if ":disabled" in selector and ".form" in selector
    ]
    assert disabled_inputs
    assert any(
        "cursor: not-allowed" in declarations and "background" in declarations
        for declarations in disabled_inputs
    )


def test_shared_tone_classes_cover_empty_loading_and_error_states() -> None:
    """AC：空态 / 加载态 / 错误提示不再各画一套——四个色调类就是全文的反馈语言。"""

    for selector in (".muted", ".bad", ".ok", ".status"):
        _css_rule(selector)
    # 角色选择器负责状态行的字号 / 间距与空行折叠，四条语气负责颜色。
    def role_rule(selector: str) -> str:
        for candidate, declarations in _css_rules():
            if selector in candidate:
                return declarations
        pytest.fail(f"theme.css 缺少规则：{selector}")

    assert "font-size" in role_rule('[role="status"]')
    assert "display: none" in role_rule('[role="status"]:empty')
    # 每个页面至少用到「次要 / 空态」这一个语气；错误与成功另两个在全站共用。
    for page in sorted(STATIC_DIR.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        assert "muted" in text, page.name
    assert any(
        "bad" in page.read_text(encoding="utf-8")
        for page in STATIC_DIR.glob("*.html")
    )


def test_cards_buttons_and_dialogs_share_one_surface_treatment() -> None:
    """#70 把盒模型留给 #77：卡片补边框 / 内边距，对话框补阴影，按钮补圆角。"""

    card = _css_rule(".card")
    assert "border" in card and "padding" in card
    assert "box-shadow" in _css_rule(".dialog")
    assert "border-radius" in _css_rule(".btn")


# ---- #108：词库页面（本地过滤 / 随机 / 正负池 / 导入文生图） ----

LEXICON_SAMPLE_TAGS_JS = """
const TAGS = [
  { id: 'silver_hair', category: 'hair', en: 'silver hair', zh: '银发',
    aliases_zh: ['银色头发'] },
  { id: 'starry_sky', category: 'environment', en: 'starry sky', zh: '星空',
    aliases_zh: [] },
  { id: 'lowres', category: 'negative', en: 'lowres', zh: '低清',
    aliases_zh: ['低分辨率'] },
  { id: 'oil_painting', category: 'style', en: 'oil painting', zh: '油画',
    aliases_zh: ['厚涂'] },
  { id: 'soft_light', category: 'extra', en: 'soft light', zh: '柔光',
    aliases_zh: [] },
];
"""

LEXICON_FILTER_HARNESS = (
    """
const [, , moduleUrl] = process.argv;
const { filterLexiconTags } = await import(moduleUrl);
"""
    + LEXICON_SAMPLE_TAGS_JS
    + """
const ids = (tags) => tags.map((tag) => tag.id);
process.stdout.write(JSON.stringify({
  category: ids(filterLexiconTags(TAGS, { category: 'negative' })),
  queryEn: ids(filterLexiconTags(TAGS, { query: 'SILVER' })),
  queryZh: ids(filterLexiconTags(TAGS, { query: '星空' })),
  queryAlias: ids(filterLexiconTags(TAGS, { query: '厚涂' })),
  both: ids(filterLexiconTags(TAGS, { category: 'style', query: 'oil' })),
  none: ids(filterLexiconTags(TAGS, { category: 'hair', query: 'starry' })),
  allDefault: ids(filterLexiconTags(TAGS)),
  padded: ids(filterLexiconTags(TAGS, { query: '  LOWRES  ' })),
}));
"""
)


@requires_node
def test_lexicon_local_filter_matches_category_en_zh_and_alias(tmp_path: Path) -> None:
    """#108：前端一次取全量词条后本地按分类 / 英文 / 中文 / 别名过滤（大小写不敏感）。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库的本地过滤应当在可测模块 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_FILTER_HARNESS, LEXICON_JS, tmp_path)
    assert rendered["category"] == ["lowres"]
    assert rendered["queryEn"] == ["silver_hair"]
    assert rendered["queryZh"] == ["starry_sky"]
    assert rendered["queryAlias"] == ["oil_painting"]
    assert rendered["both"] == ["oil_painting"]
    assert rendered["none"] == []
    assert rendered["allDefault"] == [
        "silver_hair", "starry_sky", "lowres", "oil_painting", "soft_light",
    ]
    assert rendered["padded"] == ["lowres"]


LEXICON_RANDOM_HARNESS = (
    """
const [, , moduleUrl] = process.argv;
const { randomLexiconTags, defaultPool } = await import(moduleUrl);
"""
    + LEXICON_SAMPLE_TAGS_JS
    + """
const seq = (values) => {
  let index = 0;
  return () => values[index++ % values.length];
};
const positive = randomLexiconTags(TAGS, {
  count: 2, polarity: 'positive', random: seq([0, 0])
});
const negative = randomLexiconTags(TAGS, {
  count: 5, polarity: 'negative', random: () => 0.5
});
const positiveStyle = randomLexiconTags(TAGS, {
  count: 5, polarity: 'positive', category: 'style', random: () => 0
});
const tooMany = randomLexiconTags(TAGS, {
  count: 99, polarity: 'positive', random: () => 0
});
const zero = randomLexiconTags(TAGS, { count: 0, polarity: 'positive' });
process.stdout.write(JSON.stringify({
  positive: positive.map((tag) => tag.id),
  positiveUnique: new Set(positive.map((tag) => tag.id)).size === positive.length,
  negative: negative.map((tag) => tag.id),
  positiveStyle: positiveStyle.map((tag) => tag.id),
  tooManyCount: tooMany.length,
  tooManyUnique: new Set(tooMany.map((tag) => tag.id)).size === tooMany.length,
  tooManyHasNegative: tooMany.some((tag) => tag.category === 'negative'),
  zeroLength: zero.length,
  negativePool: defaultPool(TAGS[2]),
  positivePool: defaultPool(TAGS[0]),
}));
"""
)


@requires_node
def test_lexicon_random_uses_the_default_pools_and_never_repeats(tmp_path: Path) -> None:
    """#108：随机正向取非负向分类，随机负向只取 negative；结果不重复，count 不超过池大小。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库随机选词应当在可测模块 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_RANDOM_HARNESS, LEXICON_JS, tmp_path)
    assert len(rendered["positive"]) == 2
    assert rendered["positiveUnique"] is True
    assert "lowres" not in rendered["positive"]
    assert rendered["negative"] == ["lowres"]
    assert rendered["positiveStyle"] == ["oil_painting"]
    assert rendered["tooManyCount"] == 4
    assert rendered["tooManyUnique"] is True
    assert rendered["tooManyHasNegative"] is False
    assert rendered["zeroLength"] == 0
    assert rendered["negativePool"] == "negative"
    assert rendered["positivePool"] == "positive"


LEXICON_SELECTION_HARNESS = (
    """
const [, , moduleUrl] = process.argv;
const {
  emptySelection, addToSelection, replacePoolSelection, removeFromSelection, pruneSelection
} = await import(moduleUrl);
"""
    + LEXICON_SAMPLE_TAGS_JS
    + """
let selection = emptySelection();
selection = addToSelection(selection, 'lowres', 'positive');
const negativeTagInPositive = selection.positive.includes('lowres');
selection = addToSelection(selection, 'lowres', 'negative');
const moved = {
  positive: selection.positive.includes('lowres'),
  negative: selection.negative.includes('lowres'),
};
selection = addToSelection(selection, 'silver_hair', 'negative');
const positiveTagInNegative = selection.negative.includes('silver_hair');
selection = removeFromSelection(selection, 'silver_hair', 'negative');
const removed = selection.negative.includes('silver_hair');
selection = addToSelection(selection, 'ghost', 'positive');
const pruned = pruneSelection(selection, TAGS);
const replaced = replacePoolSelection(
  { positive: ['starry_sky'], negative: ['lowres', 'silver_hair'] },
  'positive',
  ['lowres', 'starry_sky']
);
process.stdout.write(JSON.stringify({
  negativeTagInPositive,
  moved,
  positiveTagInNegative,
  removed,
  pruned,
  replaced,
}));
"""
)


@requires_node
def test_lexicon_any_tag_can_join_either_pool_and_moves_between_them(tmp_path: Path) -> None:
    """#108：分类只是默认归属；任何词条都可放进正向或负向，且不会同时出现在两边。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库正负池选择应当在可测模块 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_SELECTION_HARNESS, LEXICON_JS, tmp_path)
    assert rendered["negativeTagInPositive"] is True
    assert rendered["moved"] == {"positive": False, "negative": True}
    assert rendered["positiveTagInNegative"] is True
    assert rendered["removed"] is False
    assert rendered["pruned"] == {"positive": [], "negative": ["lowres"]}
    assert rendered["replaced"] == {
        "positive": ["lowres", "starry_sky"],
        "negative": ["silver_hair"],
    }


LEXICON_IMPORT_HARNESS = """
const [, , moduleUrl] = process.argv;
const {
  LEXICON_IMPORT_KEY,
  lexiconImportPlan,
  writeLexiconImport,
  readLexiconImport,
  lexiconFormPatch,
  applyLexiconImportToForm,
} = await import(moduleUrl);

function fakeStorage() {
  const data = new Map();
  return {
    getItem(key) { return data.has(key) ? data.get(key) : null; },
    setItem(key, value) { data.set(key, String(value)); },
    removeItem(key) { data.delete(key); },
  };
}

const normal = lexiconImportPlan(['silver hair', 'starry sky'], []);
const advanced = lexiconImportPlan(['silver hair'], ['lowres', 'blurry']);
const dedup = lexiconImportPlan(
  ['  silver hair ', 'silver hair', '', 'starry sky'],
  ['lowres', 'lowres', '  ']
);
const storage = fakeStorage();
const written = writeLexiconImport(storage, ['silver hair'], ['lowres']);
const storedRaw = storage.getItem(LEXICON_IMPORT_KEY);
const read = readLexiconImport(storage);
const afterRead = storage.getItem(LEXICON_IMPORT_KEY);
const bad = fakeStorage();
bad.setItem(LEXICON_IMPORT_KEY, '{bad');
const badRead = readLexiconImport(bad);
const controls = {
  modeEl: { value: 'normal' },
  promptEl: { value: 'old' },
  negativeEl: { value: 'old negative' },
  calls: 0,
  syncMode() { this.calls += 1; },
};
applyLexiconImportToForm(advanced, controls);
const normalControls = {
  modeEl: { value: 'advanced' },
  promptEl: { value: 'old' },
  negativeEl: { value: 'old negative' },
  calls: 0,
  syncMode() { this.calls += 1; },
};
applyLexiconImportToForm(normal, normalControls);
process.stdout.write(JSON.stringify({
  normal,
  advanced,
  dedup,
  written,
  storedRaw,
  read,
  afterRead,
  badRead,
  patch: lexiconFormPatch(advanced),
  patchKeys: Object.keys(lexiconFormPatch(advanced)).sort(),
  controls: {
    mode: controls.modeEl.value,
    prompt: controls.promptEl.value,
    negative: controls.negativeEl.value,
    calls: controls.calls,
  },
  normalControls: {
    mode: normalControls.modeEl.value,
    prompt: normalControls.promptEl.value,
    negative: normalControls.negativeEl.value,
    calls: normalControls.calls,
  },
  emptyPlan: lexiconImportPlan([], []),
}));
"""


@requires_node
def test_lexicon_import_builds_the_normal_and_advanced_handoff(tmp_path: Path) -> None:
    """#108：正向词拼成描述；有负向词切高级并分开填；只把英文词放进 sessionStorage。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库导入文生图的纯逻辑应当在 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_IMPORT_HARNESS, LEXICON_JS, tmp_path)
    normal = rendered["normal"]
    assert normal["mode"] == "normal"
    assert normal["prompt"] == "silver hair, starry sky"
    assert normal["negativePrompt"] == ""
    assert normal["href"] == "/index.html?mode=normal"
    assert normal["positive"] == ["silver hair", "starry sky"]
    assert normal["negative"] == []

    advanced = rendered["advanced"]
    assert advanced["mode"] == "advanced"
    assert advanced["prompt"] == "silver hair"
    assert advanced["negativePrompt"] == "lowres, blurry"
    assert advanced["href"] == "/index.html?mode=advanced"
    assert advanced["negative"] == ["lowres", "blurry"]
    assert rendered["dedup"]["positive"] == ["silver hair", "starry sky"]
    assert rendered["dedup"]["negative"] == ["lowres"]
    assert rendered["emptyPlan"] == {
        "mode": "normal",
        "positive": [],
        "negative": [],
        "prompt": "",
        "negativePrompt": "",
        "href": "/index.html?mode=normal",
    }

    # 只存英文词（+ mode）；中文展示文本不进 sessionStorage。
    stored = json.loads(rendered["storedRaw"])
    assert stored["positive"] == ["silver hair"]
    assert stored["negative"] == ["lowres"]
    assert all(not any("\u4e00" <= ch <= "\u9fff" for ch in word) for word in stored["positive"])
    assert rendered["written"]["href"] == "/index.html?mode=advanced"
    assert rendered["read"]["mode"] == "advanced"
    assert rendered["read"]["prompt"] == "silver hair"
    assert rendered["read"]["negativePrompt"] == "lowres"
    # 读一次即消费：刷新页面不应重复回填。
    assert rendered["afterRead"] is None
    assert rendered["badRead"] is None


@requires_node
def test_lexicon_import_patch_only_replaces_mode_and_prompt_fields(tmp_path: Path) -> None:
    """#108 AC：导入只改 mode / positive / negative，模型、分辨率与采样参数原样保留。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库导入文生图的表单回填应当在 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_IMPORT_HARNESS, LEXICON_JS, tmp_path)
    assert rendered["patchKeys"] == ["mode", "negativePrompt", "prompt"]
    assert rendered["patch"] == {
        "mode": "advanced",
        "prompt": "silver hair",
        "negativePrompt": "lowres, blurry",
    }
    assert rendered["controls"] == {
        "mode": "advanced",
        "prompt": "silver hair",
        "negative": "lowres, blurry",
        "calls": 1,
    }
    assert rendered["normalControls"] == {
        "mode": "normal",
        "prompt": "silver hair, starry sky",
        "negative": "",
        "calls": 1,
    }


LEXICON_NEGATIVE_ONLY_HARNESS = """
const [, , moduleUrl] = process.argv;
const {
  LEXICON_IMPORT_KEY,
  lexiconImportProblem,
  writeLexiconImport,
  readLexiconImport,
} = await import(moduleUrl);
function fakeStorage() {
  const data = new Map();
  return {
    getItem(key) { return data.has(key) ? data.get(key) : null; },
    setItem(key, value) { data.set(key, String(value)); },
    removeItem(key) { data.delete(key); },
  };
}
const writeStorage = fakeStorage();
const written = writeLexiconImport(writeStorage, [], ['lowres']);
const afterWrite = writeStorage.getItem(LEXICON_IMPORT_KEY);
const tampered = fakeStorage();
tampered.setItem(
  LEXICON_IMPORT_KEY,
  JSON.stringify({ mode: 'advanced', positive: [], negative: ['lowres'] })
);
const read = readLexiconImport(tampered);
process.stdout.write(JSON.stringify({
  empty: lexiconImportProblem([], []),
  negativeOnly: lexiconImportProblem([], ['lowres']),
  positiveOnly: lexiconImportProblem(['silver hair'], []),
  advanced: lexiconImportProblem(['silver hair'], ['lowres']),
  written,
  afterWrite,
  read,
  afterRead: tampered.getItem(LEXICON_IMPORT_KEY),
}));
"""


@requires_node
def test_lexicon_import_blocks_negative_only_selection_and_tampered_storage(
    tmp_path: Path,
) -> None:
    """#108 review：正向提示词必填——只选负向不能写入导入交接，坏载荷也不会进高级空表单。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库导入的业务约束应当在 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_NEGATIVE_ONLY_HARNESS, LEXICON_JS, tmp_path)
    assert rendered["empty"]
    assert rendered["negativeOnly"]
    assert "正向" in rendered["negativeOnly"]
    assert rendered["positiveOnly"] == ""
    assert rendered["advanced"] == ""
    assert rendered["written"] is None
    assert rendered["afterWrite"] is None
    assert rendered["read"] is None
    assert rendered["afterRead"] is None


LEXICON_ADMIN_FORM_HARNESS = """
const [, , moduleUrl] = process.argv;
const { lexiconTagProblem, lexiconCreatePayload, lexiconPatchPayload } = await import(moduleUrl);
const valid = { category: 'style', en: '  oil painting ', zh: ' 油画 ' };
process.stdout.write(JSON.stringify({
  create: lexiconCreatePayload(valid),
  blankEn: lexiconTagProblem({ category: 'style', en: '   ', zh: '油画' }),
  blankZh: lexiconTagProblem({ category: 'style', en: 'oil', zh: '  ' }),
  badCategory: lexiconTagProblem({ category: 'unknown', en: 'oil', zh: '油画' }),
  tooLong: lexiconTagProblem({ category: 'style', en: 'x'.repeat(201), zh: '油画' }),
  unchanged: lexiconPatchPayload(
    { category: 'style', en: 'oil', zh: '油画' },
    { category: 'style', en: 'oil', zh: '油画' }
  ),
  changedCategory: lexiconPatchPayload(
    { category: 'hair', en: 'oil', zh: '油画' },
    { category: 'style', en: 'oil', zh: '油画' }
  ),
  changedEn: lexiconPatchPayload(
    { category: 'style', en: ' new oil ', zh: '油画' },
    { category: 'style', en: 'oil', zh: '油画' }
  ),
}));
"""


@requires_node
def test_lexicon_admin_form_checks_required_fields_and_sends_only_changes(tmp_path: Path) -> None:
    """#108：管理员新增 / 编辑先做本地校验；编辑只发改过的字段，避免无意义写入。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库管理员表单校验应当在 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_ADMIN_FORM_HARNESS, LEXICON_JS, tmp_path)
    assert rendered["create"] == {
        "payload": {"category": "style", "en": "oil painting", "zh": "油画"}
    }
    for key in ("blankEn", "blankZh", "badCategory", "tooLong"):
        assert rendered[key], key
    assert rendered["unchanged"]["error"]
    assert rendered["changedCategory"] == {"payload": {"category": "hair"}}
    assert rendered["changedEn"] == {"payload": {"en": "new oil"}}


LEXICON_RENDER_HARNESS = (
    """
const [, , moduleUrl] = process.argv;
const {
  renderLexiconTagList, renderLexiconCategories, renderLexiconSelection, ALL_CATEGORY
} = await import(moduleUrl);
"""
    + LEXICON_SAMPLE_TAGS_JS
    + """
function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    className: '',
    title: '',
    type: '',
    attributes: {},
    listeners: {},
    appendChild(child) { this.children.push(child); return child; },
    replaceChildren() { this.children.length = 0; },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name)
        ? this.attributes[name] : null;
    },
  };
}
const doc = { createElement: (tag) => makeNode(tag) };
function textOf(node) {
  return [node.textContent].concat(node.children.map(textOf)).join('|');
}
function buttonsOf(node) {
  const out = [];
  if (node.tag === 'button') {
    out.push({
      text: node.textContent,
      className: node.className,
      pressed: node.getAttribute('aria-pressed'),
      label: node.getAttribute('aria-label'),
    });
  }
  node.children.forEach((child) => { out.push(...buttonsOf(child)); });
  return out;
}
const tags = TAGS.slice(0, 2);
const selection = { positive: ['silver_hair'], negative: [] };
const shown = makeNode('div');
renderLexiconTagList(shown, tags, {
  bilingual: true, selection, canManage: false, onSelect() {}, onEdit() {}, onDelete() {}
}, doc);
const englishOnly = makeNode('div');
renderLexiconTagList(englishOnly, tags, { bilingual: false, selection }, doc);
const admin = makeNode('div');
renderLexiconTagList(admin, tags, {
  bilingual: true, selection, canManage: true, onSelect() {}, onEdit() {}, onDelete() {}
}, doc);
const cats = makeNode('div');
let chosen = null;
renderLexiconCategories(cats, 'hair', (id) => { chosen = id; }, doc);
const catButtons = cats.children.map((child) => ({
  text: child.textContent,
  selected: child.getAttribute('aria-selected'),
  role: child.getAttribute('role'),
  className: child.className,
}));
cats.children.find((child) => child.textContent === '画风').listeners.click[0]();
const selected = makeNode('ul');
renderLexiconSelection(selected, selection.positive, TAGS, {
  bilingual: true, pool: 'positive', onRemove() {}
}, doc);
const emptySelected = makeNode('ul');
renderLexiconSelection(emptySelected, [], TAGS, {
  bilingual: true, pool: 'negative', onRemove() {}
}, doc);
process.stdout.write(JSON.stringify({
  shownText: textOf(shown),
  shownButtons: buttonsOf(shown),
  firstItemClass: shown.children[0].className,
  englishText: textOf(englishOnly),
  adminButtonTexts: buttonsOf(admin).map((button) => button.text),
  catCount: catButtons.length,
  firstCat: catButtons[0],
  lastCat: catButtons[catButtons.length - 1],
  hairCat: catButtons.find((button) => button.text === '发型'),
  chosen,
  selectedText: textOf(selected),
  selectedButtons: buttonsOf(selected),
  emptyText: textOf(emptySelected),
}));
"""
)


@requires_node
def test_lexicon_render_helpers_show_bilingual_text_and_admin_only_actions(
    tmp_path: Path,
) -> None:
    """#108：中英对照只影响展示；游客看不到编辑 / 删除，管理员才有入口。"""

    if not LEXICON_JS.is_file():
        pytest.fail("词库卡片渲染应当在 static/js/lexicon.js 里（#108）")

    rendered = _run_harness(LEXICON_RENDER_HARNESS, LEXICON_JS, tmp_path)
    assert "silver hair" in rendered["shownText"]
    assert "银发" in rendered["shownText"]
    assert "银发" not in rendered["englishText"]
    assert "silver hair" in rendered["englishText"]
    shown_texts = [button["text"] for button in rendered["shownButtons"]]
    assert shown_texts == ["正向", "负向", "正向", "负向"]
    assert rendered["shownButtons"][0]["pressed"] == "true"
    assert rendered["shownButtons"][1]["pressed"] == "false"
    assert "card" in rendered["firstItemClass"]
    assert "gallery-card" in rendered["firstItemClass"]
    assert "lexicon-tag" in rendered["firstItemClass"]
    assert rendered["adminButtonTexts"] == [
        "正向", "负向", "编辑", "删除", "正向", "负向", "编辑", "删除",
    ]
    assert "删除" in rendered["adminButtonTexts"]

    assert rendered["catCount"] == 20
    assert rendered["firstCat"]["text"] == "全部"
    assert rendered["firstCat"]["className"] == "btn"
    assert rendered["lastCat"]["text"] == "长句"
    assert rendered["hairCat"]["selected"] == "true"
    assert rendered["catCount"] and rendered["chosen"] == "style"
    assert "silver hair" in rendered["selectedText"]
    assert "银发" in rendered["selectedText"]
    assert [button["text"] for button in rendered["selectedButtons"]] == ["移除"]
    assert "未选择" in rendered["emptyText"]


def test_lexicon_page_wires_public_read_and_admin_controls_behind_role() -> None:
    """#108：游客可浏览 / 组合 / 导入；管理员增删改入口只在管理员身份下显示。"""

    assert LEXICON_HTML.is_file(), "词库页应当是 static/lexicon.html（#108）"
    text = LEXICON_HTML.read_text(encoding="utf-8")
    assert '<body class="page-lexicon">' in text
    assert '<header id="site-nav"></header>' in text
    assert '<link rel="stylesheet" href="/theme.css">' in text
    assert "/js/lexicon.js" in text
    assert "/js/api.js" in text
    assert "/js/nav.js" in text
    assert 'class="gallery lexicon-tags"' in text
    for marker in (
        'id="lexicon-status"',
        'id="lexicon-error"',
        'id="lexicon-categories"',
        'id="lexicon-tags"',
        'id="lexicon-search"',
        'id="lexicon-bilingual"',
        'id="lexicon-random-count"',
        'id="lexicon-random-positive"',
        'id="lexicon-random-negative"',
        'id="lexicon-positive-list"',
        'id="lexicon-negative-list"',
        'id="lexicon-clear"',
        'id="lexicon-import"',
        'id="lexicon-admin"',
        'id="lexicon-add"',
        'id="lexicon-dialog"',
        'id="lexicon-form"',
        'id="lexicon-dialog-error"',
    ):
        assert marker in text, marker
    assert re.search(r'<section[^>]*id="lexicon-admin"[^>]*\bhidden\b', text)
    assert re.search(r'id="lexicon-status"[^>]*role="status"', text)
    assert re.search(r'id="lexicon-error"[^>]*role="alert"', text)
    for name in (
        "renderNav(",
        "currentUser(",
        "unreadForNav(",
        "listLexiconTags",
        "createLexiconTag",
        "updateLexiconTag",
        "deleteLexiconTag",
        "filterLexiconTags",
        "randomLexiconTags",
        "replacePoolSelection",
        "renderLexiconTagList",
        "renderLexiconCategories",
        "renderLexiconSelection",
        "writeLexiconImport",
        "lexiconImportProblem",
        "lexiconCreatePayload",
        "lexiconPatchPayload",
    ):
        assert name in text, name
    assert re.search(r"account\.role\s*===\s*'admin'", text)
    assert "account.status !== 'frozen'" in text
    assert "window.sessionStorage" in text
    assert "/index.html?login=1" in text
    for forbidden in ("innerHTML", "img.src", "/images/", "<style", 'style="'):
        assert forbidden not in text, forbidden


def test_lexicon_admin_add_entry_is_above_the_browser_and_admin_only() -> None:
    """#122：管理员新增入口在词库页顶部，不必滑到底；非管理员仍由角色过滤隐藏。"""

    text = LEXICON_HTML.read_text(encoding="utf-8")
    admin_start = text.index('<section id="lexicon-admin"')
    layout_start = text.index('<main class="lexicon-layout">')
    assert admin_start < layout_start

    admin_section = text[admin_start : text.index("</section>", admin_start)]
    assert 'id="lexicon-add"' in admin_section
    assert ">新增词条</button>" in admin_section
    assert "adminEl.hidden = !canManage" in text
    assert "adminAddEl.addEventListener('click', openCreateDialog)" in text


def test_lexicon_dialog_textarea_has_usable_width_and_height() -> None:
    """#122：词条编辑 / 新增对话框的多行输入框占满宽度并有可用高度。"""

    text = LEXICON_HTML.read_text(encoding="utf-8")
    form = text.split('<form id="lexicon-form"', 1)[1].split("</form>", 1)[0]
    assert re.search(
        r'<label for="lexicon-form-zh">[^<]+</label>\s*'
        r'<textarea id="lexicon-form-zh"[^>]*rows="\d+"',
        form,
    )

    textarea_rules = [
        declarations
        for selector, declarations in _css_rules()
        if selector == "body.page-lexicon #lexicon-dialog textarea"
    ]
    assert textarea_rules
    assert any(
        "width: 100%" in declarations and "min-height" in declarations
        for declarations in textarea_rules
    )


def test_index_page_consumes_the_lexicon_import_without_other_form_fields() -> None:
    """#108 AC：文生图页读取 sessionStorage 导入，只改 mode / prompt / negative 三个字段。"""

    text = INDEX_HTML.read_text(encoding="utf-8")
    assert "/js/lexicon.js" in text
    assert "readLexiconImport" in text
    assert "applyLexiconImportToForm" in text
    assert "window.sessionStorage" in text
    assert "syncMode()" in text
    assert "applyLexiconImportToForm(imported" in text
    assert "请先填写正向提示词" in text
    # 导入函数只把三个控件交给 lexicon.js；其它表单项不在这个调用里。
    match = re.search(
        r"function applyLexiconImport\(\) \{(.*?)\n    \}", text, flags=re.DOTALL
    )
    assert match is not None, "index.html 应有 applyLexiconImport()"
    body = match.group(1)
    for touched in ("modeEl", "promptEl", "negativeEl", "syncMode"):
        assert touched in body, touched
    for untouched in (
        "modelEl", "resolutionEl", "countEl", "seedEl", "stepsEl", "cfgEl",
        "samplerEl", "schedulerEl", "denoiseEl", "customSizeEl",
    ):
        assert untouched not in body, untouched


LEXICON_API_HARNESS = """
const [, , moduleUrl] = process.argv;
const calls = [];
let nextBody = null;
globalThis.fetch = async (path, options) => {
  calls.push({
    path,
    method: options && options.method ? options.method : 'GET',
    body: options && options.body ? JSON.parse(options.body) : null,
  });
  const body = nextBody;
  return {
    ok: true,
    status: body === null ? 204 : 200,
    json: async () => {
      if (body === null) { throw new Error('no body'); }
      return body;
    },
  };
};
const api = await import(moduleUrl);
nextBody = {
  version: 3,
  tags: [{ id: 'a', category: 'style', en: 'a', zh: '甲', aliases_zh: [] }],
};
const listed = await api.listLexiconTags();
nextBody = { tag: { id: 'a', category: 'style', en: 'a', zh: '甲', aliases_zh: [] } };
const created = await api.createLexiconTag({ category: 'style', en: 'a', zh: '甲' });
nextBody = { tag: { id: 'a', category: 'style', en: 'a', zh: '乙', aliases_zh: [] } };
const updated = await api.updateLexiconTag('tag id', { zh: '乙' });
nextBody = null;
const deleted = await api.deleteLexiconTag('tag id');
process.stdout.write(JSON.stringify({
  listed, created, updated, deleted: deleted === undefined ? null : deleted, calls,
}));
"""


@requires_node
def test_lexicon_api_wrappers_use_the_documented_routes_and_methods(tmp_path: Path) -> None:
    """#105 / #108：公开读 GET；管理员写 POST / PATCH / DELETE，id 进 URL 前编码。"""

    rendered = _run_harness(LEXICON_API_HARNESS, API_JS, tmp_path)
    assert rendered["listed"]["version"] == 3
    assert rendered["created"]["zh"] == "甲"
    assert rendered["updated"]["zh"] == "乙"
    assert rendered["deleted"] is None
    assert rendered["calls"] == [
        {"path": "/api/lexicon/tags", "method": "GET", "body": None},
        {
            "path": "/api/lexicon/tags",
            "method": "POST",
            "body": {"category": "style", "en": "a", "zh": "甲"},
        },
        {
            "path": "/api/lexicon/tags/tag%20id",
            "method": "PATCH",
            "body": {"zh": "乙"},
        },
        {"path": "/api/lexicon/tags/tag%20id", "method": "DELETE", "body": None},
    ]
