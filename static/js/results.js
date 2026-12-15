// 生成结果的渲染层：只做 DOM 构造，不拼 URL、不碰 innerHTML。
//
// 抽成模块是为了让 tests/test_static_js.py 能用 node 真跑一遍（#20）——页面里内联的
// 渲染代码只能被 grep，改坏了测试也不会红。

import { canOpenDetail, detailButton } from './gallery.js';
import { canUpscale, upscaleButton } from './upscale.js';

/**
 * 把 API 的一张图翻译成 DOM 需要的字段。命中图的 url 由 API 给成占位图。
 * `kind` 是任务的种类（#72）：超分任务的产物只有一张，说"第 1 张"会让人以为还有别的。
 */
export function imageView(image, kind) {
  const ordinal = image.ordinal;
  const upscale = kind === 'upscale';
  return {
    // 直接用 API 的 url：命中时它就是 /censored.jpg，页面绝不自己拼取图地址（#14）。
    src: image.url,
    alt: image.blocked
      ? 'CENSORED 占位图'
      : (upscale ? '超分结果' : '生成结果 ' + (ordinal + 1)),
    caption: image.blocked
      ? '已拦截'
      : (upscale ? '超分结果（4 倍）' : '第 ' + (ordinal + 1) + ' 张'),
    downloadHref: image.download_url || null,
  };
}

/**
 * 结果页按 (ordinal, id) 全序排：命中图没有 id，但它占的序号仍然保留（#48）。
 * 一批 4 张、其中 1 张被拦时，每条结果才能唯一对上一个位置。
 */
export function sortImages(images) {
  return images.slice().sort(function (left, right) {
    if (left.ordinal !== right.ordinal) {
      return left.ordinal - right.ordinal;
    }
    return (left.id === null || left.id === undefined ? -1 : left.id) -
      (right.id === null || right.id === undefined ? -1 : right.id);
  });
}

/**
 * 清空容器并逐张渲染。`doc` 只为测试注入假 document，页面里不传；
 * `actions.onDetail(id)` 是可选的详情入口（#52）：被拦的图没有 id，不给入口；
 * `actions.onUpscale(id)` 是可选的超分入口（#72）：只有 `canUpscale` 为真的图才出现，
 * 所以超分产物（`upscalable === false`）永远没有第二个超分按钮。
 */
export function renderImages(
  task, container, doc = globalThis.document, actions = null
) {
  container.replaceChildren();
  sortImages(task.images).forEach(function (image) {
    const view = imageView(image, task.kind);
    const figure = doc.createElement('figure');
    // 卡片组件（#70）：圆角 / 底色来自 theme.css；#results 网格只管排布。
    figure.className = 'card result-card';
    const img = doc.createElement('img');
    img.src = view.src;
    img.alt = view.alt;

    // 图片文件被清理 / 行已过期后展示图端点返回 410，浏览器拿到的是 JSON，<img> 只剩一个坏图标。
    // 与其留个坏链接，不如换成一句明确的话，并把同样取不到的下载入口一起收起（#4）。
    const notice = doc.createElement('p');
    notice.textContent = '图片已过期或不可用，请重新生成';
    notice.className = 'bad';
    notice.hidden = true;
    let link = null;
    let detail = null;
    let upscale = null;
    img.addEventListener('error', function () {
      img.hidden = true;
      notice.hidden = false;
      if (link) {
        link.hidden = true;
      }
      if (detail) {
        detail.hidden = true;
      }
      if (upscale) {
        upscale.hidden = true;
      }
    });

    const caption = doc.createElement('figcaption');
    caption.textContent = view.caption;
    if (view.downloadHref) {
      link = doc.createElement('a');
      link.href = view.downloadHref;
      link.textContent = '下载 PNG';
      caption.appendChild(doc.createTextNode(' · '));
      caption.appendChild(link);
    }
    // AC 是"点任意一张图打开详情"：图本身可点，同时保留显式的「查看详情」按钮。
    const openable = Boolean(actions && actions.onDetail) && canOpenDetail(image);
    if (openable) {
      img.className = 'detail-trigger';
      img.title = '点击查看详情';
      img.addEventListener('click', function () {
        actions.onDetail(image.id);
      });
    }
    figure.appendChild(img);
    figure.appendChild(notice);
    figure.appendChild(caption);
    // 详情入口（#52）：命中审核的图没有 id，`canOpenDetail` 会把它挡掉（不出现空弹窗）。
    if (openable) {
      detail = detailButton(doc, image.id, actions.onDetail);
      figure.appendChild(detail);
    }
    // 超分入口（#72）：与详情入口同一层判定——没有 id / 命中 / 已经是产物，都不出现。
    if (actions && actions.onUpscale && canUpscale(image)) {
      upscale = upscaleButton(doc, image.id, actions.onUpscale);
      figure.appendChild(upscale);
    }
    container.appendChild(figure);
  });
}
