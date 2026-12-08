"""页面模块的契约测试：用 node 真跑 `static/js/*.js`，而不是 grep 源码（#20）。

`test_landing_page_wires_the_result_renderer`（tests/test_e2e_fake.py）只能断言页面接线，
所以「把所有图的 src 覆盖成占位图」这种回归（#14 的失效形态）它是绿的。这里把渲染逻辑
放进可导入的模块，由 node 配一个假 document 真执行一遍，再断言**产出的 src**。

同一套做法覆盖两个模块：`results.js`（图片卡片，转义与占位图）与 `queue.js`
（排队文案与终态判定，#8）。页面里内联的同类代码只能被 grep，改坏了测试不会红。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
RESULTS_JS = STATIC_DIR / "js" / "results.js"
QUEUE_JS = STATIC_DIR / "js" / "queue.js"
INDEX_HTML = STATIC_DIR / "index.html"
NODE = shutil.which("node")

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


@requires_node
def test_blocked_image_renders_the_placeholder(tmp_path: Path) -> None:
    """命中图渲染成占位图、没有下载链接、带 CENSORED 提示（#14）。"""

    cards = _render(
        _task(
            {
                "index": 0,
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
                "index": 2,
                "url": "/api/tasks/abc123/images/2",
                "download_url": "/api/tasks/abc123/images/2/download",
                "blocked": False,
            }
        ),
        tmp_path,
    )

    assert len(cards) == 1
    assert cards[0]["src"] == "/api/tasks/abc123/images/2"
    assert cards[0]["href"] == "/api/tasks/abc123/images/2/download"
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
                "index": 0,
                "url": "/api/tasks/abc123/images/0",
                "download_url": "/api/tasks/abc123/images/0/download",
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
            {
                "index": 0,
                "url": "/api/tasks/abc123/images/0",
                "download_url": "/api/tasks/abc123/images/0/download",
                "blocked": False,
            },
            {"index": 1, "url": "/censored.jpg", "download_url": None, "blocked": True},
            {
                "index": 2,
                "url": "/api/tasks/abc123/images/2",
                "download_url": "/api/tasks/abc123/images/2/download",
                "blocked": False,
            },
            {"index": 3, "url": "/censored.jpg", "download_url": None, "blocked": True},
        ),
        tmp_path,
    )

    assert [card["src"] for card in cards] == [
        "/api/tasks/abc123/images/0",
        "/censored.jpg",
        "/api/tasks/abc123/images/2",
        "/censored.jpg",
    ]
    # 命中位没有下载入口，干净位保留各自的下载地址（AC：未命中的正常可下载）。
    assert [card["href"] for card in cards] == [
        "/api/tasks/abc123/images/0/download",
        None,
        "/api/tasks/abc123/images/2/download",
        None,
    ]
    assert [card["caption"].split(" · ")[0] for card in cards] == [
        "第 1 张",
        "已拦截",
        "第 3 张",
        "已拦截",
    ]


def test_index_html_uses_the_renderer_module() -> None:
    """页面必须引用这个模块，而不是把渲染逻辑再内联回去（否则上面的用例就白测了）。"""

    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "/js/results.js" in html
    assert "img.src" not in html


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