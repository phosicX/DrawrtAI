// 作品墙（#74 / #75）：公开列表的卡片与空态。
//
// 公开面只有"看"：没有下载、没有收藏、没有登录要求（游客与登录用户看到同一面墙）。
// 卡片地址一律用后端给的 `image_url`（作品自己的公开副本），页面不拼取图地址，
// 也不认识 `/api/images/...`——那是属主自己的图，不是作品。
//
// #75 起卡片本身可点开详情弹窗：入口判定只有 `canOpenWork` 这一处（详情弹窗在
// work-detail.js），卡片不自己 fetch、不拼详情地址。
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

/** 详情入口的唯一判定：作品一定落过库（有 id），没有 id 的卡片不给入口（防一个空弹窗）。 */
export function canOpenWork(work) {
  if (!work) {
    return false;
  }
  return work.id !== null && work.id !== undefined;
}

/**
 * 分页条的唯一计算（#75）：页码夹在 `1..pages`，空结果也至少 1 页。
 * 页面只负责把 `page` / `pages` / `hasPrev` / `hasNext` 画成文字与按钮状态，
 * 不自己重复算 `Math.ceil(total / page_size)`。
 */
export function workPageRange(page) {
  const total = Math.max(0, Number(page.total) || 0);
  const pageSize = Math.max(1, Number(page.page_size) || 20);
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const current = Math.min(Math.max(1, Number(page.page) || 1), pages);
  return {
    page: current,
    pages: pages,
    total: total,
    pageSize: pageSize,
    hasPrev: current > 1,
    hasNext: current < pages,
  };
}

/**
 * 空页的落点（#75）：请求页被下架掏空 / 手改页码越界时，返回应该重取的页码；否则 null。
 * 只在"这一页是空的、但墙上有作品"时重取，避免把真正的空墙画成加载循环。
 */
export function workWallFallbackPage(page, wanted) {
  const range = workPageRange(page);
  if (page.works.length > 0 || range.total === 0) {
    return null;
  }
  return range.page !== wanted ? range.page : null;
}

/**
 * 作品墙的状态行文案：有作品时不提示；空页但墙上有作品（夹页失败）与真正的空墙分开说，
 * 免得同时出现「还没有作品」与「第 1 / 1 页」。
 */
export function workWallStatusText(page) {
  if (page.works.length > 0) {
    return '';
  }
  return workPageRange(page).total > 0 ? '这一页暂时没有作品。' : workWallEmptyMessage();
}

/**
 * 把作品按给定顺序画成墙。只画"看"的元素：图片、标题、作者与通过时间。
 * `actions.onOpen(id)` 由页面提供（打开作品详情弹窗）；卡片本身与「查看详情」按钮都走它。
 * `doc` 只为测试注入假 document。
 */
export function renderWorkWall(works, container, actions, doc = globalThis.document) {
  container.replaceChildren();
  (works || []).forEach(function (work) {
    const view = workCardView(work);
    const figure = doc.createElement('figure');
    figure.className = 'card gallery-card work-card';
    figure.title = '点击查看作品详情';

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

    if (actions && actions.onOpen && canOpenWork(view)) {
      // 整张卡片可点（鼠标随手点图也是这个入口）；键盘与读屏走下面那个可见按钮。
      figure.addEventListener('click', function () {
        actions.onOpen(view.id);
      });
      img.className = 'detail-trigger';

      const detail = doc.createElement('button');
      detail.type = 'button';
      detail.className = 'btn';
      detail.textContent = '查看详情';
      detail.addEventListener('click', function (event) {
        if (event && typeof event.stopPropagation === 'function') {
          event.stopPropagation();
        }
        actions.onOpen(view.id);
      });
      figure.appendChild(detail);
    }

    container.appendChild(figure);
  });
}