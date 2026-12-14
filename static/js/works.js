// 作品墙（#74）：公开列表的卡片与空态。
//
// 公开面只有"看"：没有下载、没有收藏、没有登录要求（游客与登录用户看到同一面墙）。
// 卡片地址一律用后端给的 `image_url`（作品自己的公开副本），页面不拼取图地址，
// 也不认识 `/api/images/...`——那是属主自己的图，不是作品。
//
// 与 gallery.js 分开：`gallery.js` 是"我的图墙"（历史 / 收藏 / 资产），语义不同，不混用。
// 抽成模块是为了 `tests/test_static_js.py` 能用 node 真跑（与 #20 起的做法一致）。

import { formatTime } from './format.js';

/** 一张作品 → 卡片要显示的字段；`author_nickname` 已由后端处理成「已注销」。 */
export function workCardView(work) {
  const size = work.width + '×' + work.height;
  return {
    id: work.id,
    src: work.image_url,
    alt: '作品 ' + work.id,
    title: work.title,
    author: work.author_nickname,
    caption: formatTime(work.approved_at) + ' · ' + work.author_nickname + ' · ' + size,
  };
}

/** 作品墙空态：游客与登录用户同一句（墙上的内容不因登录而不同）。 */
export function workWallEmptyMessage() {
  return '还没有作品：等第一件作品通过审批后会出现在这里。';
}

/**
 * 把作品按给定顺序画成墙。只画"看"的元素：图片、标题、作者与通过时间。
 * `doc` 只为测试注入假 document。
 */
export function renderWorkWall(works, container, doc = globalThis.document) {
  container.replaceChildren();
  (works || []).forEach(function (work) {
    const view = workCardView(work);
    const figure = doc.createElement('figure');
    figure.className = 'card gallery-card';

    const img = doc.createElement('img');
    img.src = view.src;
    img.alt = view.alt;
    img.loading = 'lazy';

    const title = doc.createElement('figcaption');
    title.textContent = view.title;

    const meta = doc.createElement('p');
    meta.className = 'muted';
    meta.textContent = view.caption;

    figure.appendChild(img);
    figure.appendChild(title);
    figure.appendChild(meta);
    container.appendChild(figure);
  });
}