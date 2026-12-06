"""页面渲染的契约测试：用 node 真跑 `static/js/results.js`，而不是 grep 源码（#20）。

`test_landing_page_wires_the_result_renderer`（tests/test_e2e_fake.py）只能断言页面接线，
所以「把所有图的 src 覆盖成占位图」这种回归（#14 的失效形态）它是绿的。这里把渲染逻辑
放进可导入的模块，由 node 配一个假 document 真执行一遍，再断言**产出的 src**。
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
INDEX_HTML = STATIC_DIR / "index.html"
NODE = shutil.which("node")

# 只有真正要执行 JS 的用例依赖 node；页面接线那条用纯 Python 断言，不该被一起跳过。
requires_node = pytest.mark.skipif(
    NODE is None, reason="需要 node 才能执行页面渲染逻辑；本机没装 node 时跳过（#20）"
)

HARNESS = """
const [, , resultsUrl, taskJson] = process.argv;
const { renderImages } = await import(resultsUrl);

function makeNode(tag) {
  return {
    tag,
    children: [],
    textContent: '',
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    replaceChildren() {
      this.children.length = 0;
    },
  };
}

const doc = {
  createElement: (tag) => makeNode(tag),
  createTextNode: (text) => ({ text }),
};

const container = makeNode('div');
renderImages(JSON.parse(taskJson), container, doc);

const cards = container.children.map((figure) => {
  const img = figure.children[0];
  const caption = figure.children[1];
  const link = caption.children.find((child) => child.tag === 'a');
  const captionText = [caption.textContent, ...caption.children.map((child) => child.text ?? '')]
    .join('');
  return {
    src: img.src ?? null,
    alt: img.alt ?? null,
    caption: captionText,
    href: link ? link.href ?? null : null,
  };
});

process.stdout.write(JSON.stringify(cards));
"""


def _render(task: dict[str, Any], tmp_path: Path) -> list[dict[str, Any]]:
    if not RESULTS_JS.is_file():
        pytest.fail(f"页面渲染逻辑应当在可测模块里：缺少 {RESULTS_JS}（#20）")
    harness = tmp_path / "harness.mjs"
    harness.write_text(HARNESS, encoding="utf-8")
    completed = subprocess.run(
        [NODE or "node", str(harness), RESULTS_JS.as_uri(), json.dumps(task)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    parsed: list[dict[str, Any]] = json.loads(completed.stdout)
    return parsed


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


@requires_node
def test_mixed_batch_keeps_each_image_on_its_own_url(tmp_path: Path) -> None:
    """同批次逐张渲染：干净图与占位图各走各的 src，不许被整批覆盖。"""

    cards = _render(
        _task(
            {
                "index": 0,
                "url": "/api/tasks/abc123/images/0",
                "download_url": None,
                "blocked": False,
            },
            {"index": 1, "url": "/censored.jpg", "download_url": None, "blocked": True},
        ),
        tmp_path,
    )

    assert [card["src"] for card in cards] == ["/api/tasks/abc123/images/0", "/censored.jpg"]


def test_index_html_uses_the_renderer_module() -> None:
    """页面必须引用这个模块，而不是把渲染逻辑再内联回去（否则上面的用例就白测了）。"""

    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "/js/results.js" in html
    assert "img.src" not in html