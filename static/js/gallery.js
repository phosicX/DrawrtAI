// 历史与收藏共用的图片墙（#50）。
//
// 只做视图与"点一下应该变成什么"的判定，不自己拼取图地址、不碰 innerHTML：
// 卡片字段全部来自后端列表（url / download_url / created_at / 尺寸 / 收藏状态 / 是否在资产里），
// 收藏开关只有 `toggleFavorite` + `favoriteLabel` 这一份实现（历史与收藏页共用，
// #52 的详情弹窗也复用它）；详情入口的判定与按钮同理只有 `canOpenDetail` + `detailButton`。
// #71 的「加入 / 移出资产」入口也在这里长出来，文案与判定归 asset.js。
// 抽成模块是为了 tests/test_static_js.py 能用 node 真跑（#20/#47）。

import { assetButtonLabel, canAddToAsset } from './asset.js';
import { formatTime } from './format.js';
import { canUpscale, upscaleButton } from './upscale.js';

/** 收藏开关的唯一判定：点一下之后应该是什么状态（不是"取反按钮文案"）。 */
export function toggleFavorite(favorited) {
  return !favorited;
}

/** 收藏按钮文案也只有一个来源，历史与收藏页不会各写一套。 */
export function favoriteLabel(favorited) {
  return favorited ? '取消收藏' : '收藏';
}

/**
 * 详情入口的唯一判定（#52）：必须真的落过库（有 id），且不是命中审核的占位图。
 * 任务结果页里被拦的图 `id=null`、`blocked=true`，两种判据都指向"没有入口"。
 */
export function canOpenDetail(image) {
  if (!image || image.blocked === true) {
    return false;
  }
  return image.id !== null && image.id !== undefined;
}

/** 「查看详情」按钮的唯一构造：历史 / 收藏 / 结果页都从这张卡片打开同一个弹窗。 */
export function detailButton(doc, imageId, onDetail) {
  const button = doc.createElement('button');
  button.type = 'button';
  button.className = 'btn';
  button.textContent = '查看详情';
  button.addEventListener('click', function () {
    onDetail(imageId);
  });
  return button;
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
  return '还没有图片：去文生图页生成一张吧。';
}

/**
 * 加载中被再次请求时的合并规则（#50 复审 blocker 1）。
 *
 * 页面的 `loadGallery` 只允许一个请求在飞；新请求排队到本轮结束后补跑。补跑必须保留
 * 调用方原本的意图：任何一次是 reset 才重拉第一页，否则（连点「加载更多」）接着翻页。
 */
export function mergePendingReset(pendingReset, reset) {
  return Boolean(pendingReset) || Boolean(reset);
}

/** 一张列表图片 → DOM 需要的字段。URL 原样用后端给的，页面不自己拼。 */
export function cardView(image) {
  const size = image.width + '×' + image.height;
  const inAsset = image.in_asset === true;
  // 资产卡片带「加入于」（#71）：`added_at` 只有资产列表有，历史 / 收藏的标题保持原样。
  const added = image.added_at ? ' · 加入于 ' + formatTime(image.added_at) : '';
  return {
    id: image.id,
    src: image.url,
    alt: '生成图片 ' + image.id,
    caption: formatTime(image.created_at) + ' · ' + size + ' · ' + image.model_name + added,
    downloadHref: image.download_url || null,
    favorited: image.favorited === true,
    favoriteLabel: favoriteLabel(image.favorited === true),
    inAsset: inAsset,
    assetLabel: assetButtonLabel(inAsset),
    // #72：服务端按 kind 算好的判据；超分产物是 false，所以卡片上没有第二个超分入口。
    upscalable: image.upscalable === true,
  };
}

/**
 * 清空容器并按给定顺序重画整面墙。
 * `actions.onFavorite(id, next)` / `actions.onDelete(id)` / `actions.onDetail(id)` 由页面提供
 * （返回 Promise 也不管，页面自己更新状态后重画）；#71 多了两个可选入口：
 * `actions.onAddAsset(id)` 画「加入资产 / 已在资产」，`actions.onRemoveAsset(id)` 画「移出资产」。
 * `doc` 只为测试注入假 document。
 */
export function renderGallery(images, container, actions, doc = globalThis.document) {
  container.replaceChildren();
  images.forEach(function (image) {
    const view = cardView(image);
    const figure = doc.createElement('figure');
    // 卡片组件（#70）：圆角 / 底色来自 theme.css，网格排布仍归 .gallery 与 .gallery-card。
    figure.className = 'card gallery-card';

    const img = doc.createElement('img');
    img.src = view.src;
    img.alt = view.alt;
    img.loading = 'lazy';

    // AC 是"点任意一张图打开详情"：图本身可点，同时保留显式的「查看详情」按钮。
    const openable = Boolean(actions.onDetail) && canOpenDetail(view);
    if (openable) {
      img.className = 'detail-trigger';
      img.title = '点击查看详情';
      img.addEventListener('click', function () {
        actions.onDetail(view.id);
      });
    }

    const notice = doc.createElement('p');
    notice.textContent = '图片已过期或不可用';
    notice.className = 'bad';
    notice.hidden = true;
    let download = null;
    let favorite = null;
    let asset = null;
    let removeAsset = null;
    let detail = null;
    let upscale = null;
    img.addEventListener('error', function () {
      img.hidden = true;
      notice.hidden = false;
      // 取不到的图也不该留一个会 410 的下载 / 收藏 / 资产 / 详情 / 超分入口。
      [download, favorite, asset, removeAsset, detail, upscale].forEach(function (element) {
        if (element) {
          element.hidden = true;
        }
      });
    });

    const caption = doc.createElement('figcaption');
    caption.textContent = view.caption;

    download = doc.createElement('a');
    download.className = 'btn';
    download.href = view.downloadHref;
    download.textContent = '下载 PNG';

    favorite = doc.createElement('button');
    favorite.type = 'button';
    favorite.className = 'btn';
    favorite.textContent = view.favoriteLabel;
    favorite.addEventListener('click', function () {
      actions.onFavorite(view.id, toggleFavorite(view.favorited));
    });

    figure.appendChild(img);
    figure.appendChild(notice);
    figure.appendChild(caption);
    figure.appendChild(download);
    figure.appendChild(favorite);
    // 「加入资产」（#71）：已在资产里时按钮可见但禁用——用户能看到原因，而不是按钮凭空消失。
    if (actions.onAddAsset && canAddToAsset(view)) {
      asset = doc.createElement('button');
      asset.type = 'button';
      asset.className = 'btn';
      asset.textContent = view.assetLabel;
      asset.disabled = view.inAsset;
      asset.addEventListener('click', function () {
        if (!view.inAsset) {
          actions.onAddAsset(view.id);
        }
      });
      figure.appendChild(asset);
    }
    // 详情入口（#52）：历史与收藏打开同一个弹窗；没有 id 的图不给入口（防一个空弹窗）。
    if (openable) {
      detail = detailButton(doc, view.id, actions.onDetail);
      figure.appendChild(detail);
    }
    // 「移出资产」（#71）：只在资产面板里出现；只摘标记，不删图，所以不用危险色。
    if (actions.onRemoveAsset) {
      removeAsset = doc.createElement('button');
      removeAsset.type = 'button';
      removeAsset.className = 'btn';
      removeAsset.textContent = '移出资产';
      removeAsset.addEventListener('click', function () {
        actions.onRemoveAsset(view.id);
      });
      figure.appendChild(removeAsset);
    }
    // 删除只在调用方给了 handler 时出现：票面（#50）只要求历史有删除，收藏页保持"下载 / 取消收藏"。
    if (actions.onDelete) {
      const remove = doc.createElement('button');
      remove.type = 'button';
      remove.className = 'btn btn--danger';
      remove.textContent = '删除';
      remove.addEventListener('click', function () {
        actions.onDelete(view.id);
      });
      figure.appendChild(remove);
    }
    // 超分入口（#72）：与详情入口同一份判定；产物（upscalable=false）不出现。
    if (actions.onUpscale && canUpscale(view)) {
      upscale = upscaleButton(doc, view.id, actions.onUpscale);
      figure.appendChild(upscale);
    }
    container.appendChild(figure);
  });
}
