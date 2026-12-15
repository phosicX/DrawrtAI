// 图片详情弹窗（#52）：历史、收藏、任务结果页共用的同一个弹窗。
//
// 这里只做三件事，且都只做一次：
// 1. 元数据行的字段与顺序（`detailRows`）——页面不再各抄一份标签；
// 2. 详情 DOM 的构造（`renderDetail` / `mountDetailDialog`），渲染一律 createElement / textContent；
// 3. 「复用参数」翻译成高级模式表单值（`reuseFormValues`）——seed 保留原值，尺寸走自定义分辨率。
//
// 收藏开关仍然复用 gallery.js 的 `toggleFavorite` / `favoriteLabel`：详情不另写一套实现。
// 详情入口的判定与按钮也归 gallery.js（`canOpenDetail` / `detailButton`），三个入口共用一份。
// #71 的「加入资产」复用 asset.js 的文案与判定，详情不另写一套。
//
// #72 起弹窗里还挂着「超分 4 倍」：入口判定来自服务端的 `upscalable` / `upscale_image_id`
// （见 upscale.js），提交与轮询由页面注入，弹窗自己不 fetch，也不认识页面上的列表。

import { assetButtonLabel, assetErrorText } from './asset.js';
import { favoriteLabel, toggleFavorite } from './gallery.js';
import {
  hasProduct,
  hasUpscaleProduct,
  upscaleButtonLabel,
  upscaleDoneText,
  upscaleSubmittedText,
} from './upscale.js';

const EMPTY = '（无）';

/**
 * 弹窗状态行的唯一出口（#77）：进行中 / 提示走 `.muted`，动作成功走 `.ok`，
 * 失败与不可用走 `.bad`；失败时状态位改成 `role="alert"`，其余时候是 `role="status"`。
 * 空文案由 theme.css 收起，不留一条空白间距。
 */
function showStatus(els, text, tone) {
  // 先定 role 再换文案：live region 要在内容变化之前就已经在页面上。
  els.status.setAttribute('role', tone === 'bad' ? 'alert' : 'status');
  els.status.className = tone;
  els.status.textContent = text;
}

/** 详情弹窗的元数据行（固定顺序）。负向词只展示后端给的那份，不含服务端强制词。 */
export function detailRows(detail) {
  return [
    { label: '模型', value: detail.model_name || detail.model || EMPTY },
    { label: '尺寸', value: detail.width + '×' + detail.height },
    { label: '模式', value: detail.mode === 'advanced' ? '高级' : '普通' },
    { label: '步数', value: String(detail.steps) },
    { label: 'CFG', value: String(detail.cfg) },
    { label: '采样器', value: detail.sampler },
    { label: '调度器', value: detail.scheduler },
    { label: '降噪', value: String(detail.denoise) },
    { label: '种子', value: String(detail.seed) },
    { label: '正向提示词', value: detail.prompt || EMPTY },
    { label: '负向提示词', value: detail.negative_prompt || EMPTY },
  ];
}

/**
 * 详情 → 高级模式表单值（页面只负责把值写进控件）。
 * 尺寸一律走自定义分辨率：原图的尺寸未必还在当前清单的白名单里，但它一定合法（64–1536、8 的倍数）。
 */
export function reuseFormValues(detail) {
  return {
    mode: 'advanced',
    prompt: detail.prompt || '',
    model: detail.model || '',
    negativePrompt: detail.negative_prompt || '',
    customSize: true,
    customWidth: String(detail.width),
    customHeight: String(detail.height),
    seed: String(detail.seed),
    steps: String(detail.steps),
    cfg: String(detail.cfg),
    denoise: String(detail.denoise),
    samplerName: detail.sampler || '',
    scheduler: detail.scheduler || '',
  };
}

/** 把详情写进弹窗（或任何给定的元素组）；不读全局 document，测试可注入假节点。 */
export function renderDetail(detail, els, doc = globalThis.document) {
  els.img.hidden = false;
  els.img.src = detail.url;
  els.img.alt = '生成图片 ' + detail.id;

  els.meta.replaceChildren();
  detailRows(detail).forEach(function (row) {
    const term = doc.createElement('dt');
    term.textContent = row.label;
    const value = doc.createElement('dd');
    value.textContent = row.value;
    els.meta.appendChild(term);
    els.meta.appendChild(value);
  });

  els.download.href = detail.download_url;
  els.download.hidden = !detail.download_url;
  els.favorite.textContent = favoriteLabel(detail.favorited === true);
  els.favorite.hidden = false;
  // 「加入资产」（#71）：已在资产里时按钮保持可见但禁用，用户能看到原因。
  if (els.asset) {
    els.asset.textContent = assetButtonLabel(detail.in_asset === true);
    els.asset.disabled = detail.in_asset === true;
    els.asset.hidden = false;
  }

  // 超分入口（#72）：产物自己没有入口（`upscalable=false` 且没有产物 id）；
  // 源图已经有产物时按钮变成「查看超分产物」，不再重复跑一次。
  els.upscale.hidden = detail.upscalable !== true && !hasUpscaleProduct(detail);
  els.upscale.textContent = upscaleButtonLabel(detail);
  els.upscale.disabled = false;
}

/** 弹窗骨架：页面只放一个空的 `<dialog id="detail-dialog">`，内容与行为都归本模块。 */
export function buildDetailContent(dialog, doc = globalThis.document) {
  dialog.replaceChildren();

  const title = doc.createElement('h2');
  title.textContent = '图片详情';

  const status = doc.createElement('p');
  status.className = 'muted';
  status.setAttribute('role', 'status');

  const img = doc.createElement('img');
  img.className = 'detail-image';
  img.alt = '图片详情';
  img.hidden = true;

  const meta = doc.createElement('dl');
  meta.className = 'detail-meta';

  const actions = doc.createElement('div');
  actions.className = 'detail-actions';

  const download = doc.createElement('a');
  download.className = 'btn';
  download.textContent = '查看原图';
  download.target = '_blank';
  download.rel = 'noopener';

  const favorite = doc.createElement('button');
  favorite.type = 'button';
  favorite.className = 'btn';

  const asset = doc.createElement('button');
  asset.type = 'button';
  asset.className = 'btn';
  asset.textContent = assetButtonLabel(false);
  asset.hidden = true;

  const reuse = doc.createElement('button');
  reuse.type = 'button';
  reuse.className = 'btn btn--primary';
  reuse.textContent = '复用参数';

  // #72：超分按钮与详情同生命周期；显隐与文案由 renderDetail 按服务端字段决定。
  const upscale = doc.createElement('button');
  upscale.type = 'button';
  upscale.className = 'btn';
  upscale.textContent = upscaleButtonLabel(null);
  upscale.hidden = true;

  const close = doc.createElement('button');
  close.type = 'button';
  close.className = 'btn';
  close.textContent = '关闭';

  actions.appendChild(download);
  actions.appendChild(favorite);
  actions.appendChild(asset);
  actions.appendChild(upscale);
  actions.appendChild(reuse);
  actions.appendChild(close);

  dialog.appendChild(title);
  dialog.appendChild(status);
  dialog.appendChild(img);
  dialog.appendChild(meta);
  dialog.appendChild(actions);

  return {
    img: img,
    meta: meta,
    status: status,
    download: download,
    favorite: favorite,
    asset: asset,
    upscale: upscale,
    reuse: reuse,
    close: close,
  };
}

/**
 * 挂一个详情弹窗，返回 `{open, close, elements}`。
 *
 * `options.loadDetail(id)` / `options.setFavorite(id, next)` 由页面注入（api.js 的两个函数），
 * `options.onReuse(detail)` 在弹窗关闭之后调用，`options.onFavoriteChanged(updated)` 供页面
 * 刷新自己的列表。模块不直接 fetch，也不认识页面上的表单。
 */
export function mountDetailDialog(dialog, options) {
  const doc = options.doc || globalThis.document;
  const els = buildDetailContent(dialog, doc);
  let current = null;
  let favoriteBusy = false;
  let assetBusy = false;
  let upscaleBusy = false;

  function close() {
    if (typeof dialog.close === 'function') {
      dialog.close();
    }
    dialog.open = false;
  }

  function openDialog() {
    if (dialog.open === true) {
      return;
    }
    if (typeof dialog.showModal === 'function') {
      dialog.showModal();
    } else {
      dialog.open = true;
    }
  }

  function reset() {
    current = null;
    els.img.hidden = true;
    els.img.src = '';
    els.meta.replaceChildren();
    els.download.hidden = true;
    els.download.href = '';
    els.favorite.hidden = true;
    els.favorite.disabled = false;
    els.asset.hidden = true;
    els.asset.disabled = false;
    els.upscale.hidden = true;
    els.upscale.disabled = false;
    els.reuse.disabled = true;
    showStatus(els, '', 'muted');
  }

  async function open(id) {
    reset();
    showStatus(els, '加载中…', 'muted');
    openDialog();
    try {
      const detail = await options.loadDetail(id);
      current = detail;
      renderDetail(detail, els, doc);
      // 没有注入 addAsset 的页面（例如文生图页结果弹窗）不显示「加入资产」。
      if (!options.addAsset) {
        els.asset.hidden = true;
      }
      els.reuse.disabled = false;
      showStatus(els, '', 'muted');
    } catch (err) {
      showStatus(els, err && err.status === 410
        ? '这张图已过期，无法查看详情。'
        : '详情加载失败，请稍后再试。', 'bad');
    }
  }

  els.close.addEventListener('click', close);

  // 详情取到了、但原图在打开弹窗的过程中被清理：不留一个坏图标（与卡片同一降级口径）。
  els.img.addEventListener('error', function () {
    if (!current) {
      return;
    }
    els.img.hidden = true;
    showStatus(els, '图片已不可用（可能已过期）。', 'bad');
  });

  els.favorite.addEventListener('click', async function () {
    if (!current || favoriteBusy) {
      return;
    }
    const detail = current;
    favoriteBusy = true;
    els.favorite.disabled = true;
    try {
      // 唯一开关：新状态由 gallery.js 判定，不在这里写 `!favorited`。
      const next = toggleFavorite(detail.favorited === true);
      const updated = await options.setFavorite(detail.id, next);
      detail.favorited = updated.favorited === true;
      els.favorite.textContent = favoriteLabel(detail.favorited);
      if (options.onFavoriteChanged) {
        options.onFavoriteChanged(updated);
      }
    } catch (err) {
      showStatus(els, err && err.status === 410
        ? '这张图已过期，无法收藏。'
        : '收藏失败，请稍后再试。', 'bad');
    } finally {
      favoriteBusy = false;
      els.favorite.disabled = false;
    }
  });

  els.asset.addEventListener('click', async function () {
    if (!current || assetBusy || !options.addAsset || current.in_asset === true) {
      return;
    }
    const detail = current;
    assetBusy = true;
    els.asset.disabled = true;
    try {
      const updated = await options.addAsset(detail.id);
      detail.in_asset = true;
      els.asset.textContent = assetButtonLabel(true);
      if (options.onAssetChanged) {
        options.onAssetChanged(updated);
      }
    } catch (err) {
      showStatus(els, assetErrorText(err), 'bad');
    } finally {
      assetBusy = false;
      els.asset.disabled = detail.in_asset === true;
    }
  });

  els.upscale.addEventListener('click', async function () {
    if (!current || upscaleBusy) {
      return;
    }
    const detail = current;
    // 已有产物：按钮就是"看它"，不再提交一次（幂等由服务端兜底，但没必要来回一趟）。
    if (hasUpscaleProduct(detail)) {
      await open(detail.upscale_image_id);
      return;
    }
    if (!options.upscale || !options.waitForTask) {
      showStatus(els, '当前页面没有接超分（#72）。', 'bad');
      return;
    }
    upscaleBusy = true;
    els.upscale.disabled = true;
    try {
      const result = await options.upscale(detail.id);
      showStatus(els, upscaleSubmittedText(result), 'muted');
      if (hasProduct(result)) {
        await open(result.image_id);
        return;
      }
      const task = await options.waitForTask(result.task_id);
      showStatus(els, upscaleDoneText(task), task && task.status === 'completed' ? 'ok' : 'bad');
      const product = task && task.images ? task.images[0] : null;
      if (product && product.id !== null && product.id !== undefined) {
        await open(product.id);
      }
    } catch (err) {
      showStatus(els, err && err.status === 410
        ? '源图已过期，无法超分。'
        : (err && err.status === 429 ? '队列已满，请稍后再试。' : '超分失败，请稍后再试。'), 'bad');
    } finally {
      upscaleBusy = false;
      els.upscale.disabled = false;
    }
  });

  els.reuse.addEventListener('click', function () {
    if (!current) {
      return;
    }
    const detail = current;
    // AC：关弹窗 → 再切高级模式并回填（页面负责后两步）。
    close();
    if (options.onReuse) {
      options.onReuse(detail);
    }
  });

  return { open: open, close: close, elements: els };
}

/** 地址栏里的 `?reuse=<id>`：只认正整数图片 id，其余一律当作没有。 */
export function reuseImageId(search) {
  const raw = new URLSearchParams(search || '').get('reuse');
  if (raw === null || !/^\d+$/.test(raw)) {
    return null;
  }
  const id = Number(raw);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}
