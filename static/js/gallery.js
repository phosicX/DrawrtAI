// 历史与收藏共用的图片墙（#50）。
//
// 只做视图与"点一下应该变成什么"的判定，不自己拼取图地址、不碰 innerHTML：
// 卡片字段全部来自后端列表（url / download_url / created_at / 尺寸 / 收藏状态），
// 收藏开关只有 `toggleFavorite` + `favoriteLabel` 这一份实现（历史与收藏页共用，
// #52 的详情页也复用它）。抽成模块是为了 tests/test_static_js.py 能用 node 真跑（#20/#47）。

/** 后端时间统一是 naive UTC（ADR-0006 §5）：补 Z 再按浏览器时区展示到分钟。 */
export function formatTime(value) {
  if (!value) {
    return '—';
  }
  const text = String(value);
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const date = new Date(hasZone ? text : text + 'Z');
  if (Number.isNaN(date.getTime())) {
    return text;
  }
  const pad = function (n) { return String(n).padStart(2, '0'); };
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) +
    ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
}

/** 收藏开关的唯一判定：点一下之后应该是什么状态（不是"取反按钮文案"）。 */
export function toggleFavorite(favorited) {
  return !favorited;
}

/** 收藏按钮文案也只有一个来源，历史与收藏页不会各写一套。 */
export function favoriteLabel(favorited) {
  return favorited ? '取消收藏' : '收藏';
}

/** 删除确认的固定文案：用户必须知道收藏会一起没（不是只删这一页的卡片）。 */
export function deleteConfirmText() {
  return '删除后图片与文件会立刻消失，收藏也会一起没有。确定删除？';
}

/** 空态文案：游客先看到"登录后查看"，登录后按分区给行动建议。 */
export function emptyMessage(scope, signedIn) {
  if (!signedIn) {
    return '登录后查看';
  }
  if (scope === 'favorites') {
    return '还没有收藏：在历史里点「收藏」。';
  }
  return '还没有图片：回主页生成一张吧。';
}

/** 一张列表图片 → DOM 需要的字段。URL 原样用后端给的，页面不自己拼。 */
export function cardView(image) {
  const size = image.width + '×' + image.height;
  return {
    id: image.id,
    src: image.url,
    alt: '生成图片 ' + image.id,
    caption: formatTime(image.created_at) + ' · ' + size + ' · ' + image.model_name,
    downloadHref: image.download_url || null,
    favorited: image.favorited === true,
    favoriteLabel: favoriteLabel(image.favorited === true),
  };
}

/**
 * 清空容器并按给定顺序重画整面墙。
 * `actions.onFavorite(id, next)` / `actions.onDelete(id)` 由页面提供（返回 Promise 也不管，
 * 页面自己更新状态后重画）；`doc` 只为测试注入假 document。
 */
export function renderGallery(images, container, actions, doc = globalThis.document) {
  container.replaceChildren();
  images.forEach(function (image) {
    const view = cardView(image);
    const figure = doc.createElement('figure');
    figure.className = 'gallery-card';

    const img = doc.createElement('img');
    img.src = view.src;
    img.alt = view.alt;
    img.loading = 'lazy';

    const notice = doc.createElement('p');
    notice.textContent = '图片已过期或不可用';
    notice.hidden = true;
    let download = null;
    let favorite = null;
    img.addEventListener('error', function () {
      img.hidden = true;
      notice.hidden = false;
      // 取不到的图也不该留一个会 410 的下载 / 收藏入口。
      if (download) {
        download.hidden = true;
      }
      if (favorite) {
        favorite.hidden = true;
      }
    });

    const caption = doc.createElement('figcaption');
    caption.textContent = view.caption;

    download = doc.createElement('a');
    download.href = view.downloadHref;
    download.textContent = '下载 PNG';

    favorite = doc.createElement('button');
    favorite.type = 'button';
    favorite.textContent = view.favoriteLabel;
    favorite.addEventListener('click', function () {
      actions.onFavorite(view.id, toggleFavorite(view.favorited));
    });

    const remove = doc.createElement('button');
    remove.type = 'button';
    remove.textContent = '删除';
    remove.addEventListener('click', function () {
      actions.onDelete(view.id);
    });

    figure.appendChild(img);
    figure.appendChild(notice);
    figure.appendChild(caption);
    figure.appendChild(download);
    figure.appendChild(favorite);
    figure.appendChild(remove);
    container.appendChild(figure);
  });
}