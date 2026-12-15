// 作品详情弹窗与「复用参数」（#75）。
//
// 公开面的详情与「我的图」的详情（detail.js）不是一回事：这里的数据来自作品快照
// （标题 / 描述 / 作者 / 元数据），没有下载地址，也没有收藏 / 资产入口；提示词按作者的
// 隐藏标记决定有没有——隐藏时统一显示 `hiddenPromptText()`，不回填、不猜。
//
// 纯函数（`workPromptText` / `workMetaRows` / `workReuseValues` / `reuseWorkId`）可以被
// `tests/test_static_js.py` 用 node 直接跑；弹窗的 DOM 与行为（复用、作者下架、管理员强制
// 下架）与 detail.js 同一风格：页面注入 `loadDetail` / `offline` / `forceOffline`，
// 模块自己不 fetch，也不认识页面上的列表。
//
// 下架后的可见性由后端保证（公开列表不再出现、对游客与他人详情与取图一律 404；
// 属主与管理员仍能追溯），页面只负责把结果画成一句话。

import { formatTime } from './format.js';

/**
 * 弹窗状态行的唯一出口（#77）：提示走 `.muted`，动作成功走 `.ok`，失败与不可用走 `.bad`；
 * 失败时状态位改成 `role="alert"`，其余时候是 `role="status"`。空文案由 theme.css 收起。
 */
function showStatus(els, text, tone) {
  // 先定 role 再换文案：live region 要在内容变化之前就已经在页面上。
  els.status.setAttribute('role', tone === 'bad' ? 'alert' : 'status');
  els.status.className = tone;
  els.status.textContent = text;
}

/** 作者隐藏提示词时，详情里显示的唯一文案（不给"空字符串"，用户得知道是没公开）。 */
export function hiddenPromptText() {
  return '作者未公开参数';
}

/**
 * 提示词是否公开：只认后端的 `hide_prompt`，缺字段时按"两段都为空"处理。
 * `withheld=true` 表示作者选择不公开（两段都显示统一说明）；`withheld=false` 时两段
 * 仍可能是空字符串（公开了但没写），两者不要混为一谈。
 */
export function workPromptText(work) {
  if (work.hide_prompt === true) {
    return { withheld: true, positive: hiddenPromptText(), negative: hiddenPromptText() };
  }
  const positive = work.positive_prompt === null || work.positive_prompt === undefined
    ? ''
    : work.positive_prompt;
  const negative = work.negative_prompt === null || work.negative_prompt === undefined
    ? ''
    : work.negative_prompt;
  return { withheld: false, positive: positive, negative: negative };
}

/** 详情弹窗的元数据行（固定顺序）；提示词两行由 `workPromptText` 决定内容。 */
export function workMetaRows(work) {
  const prompts = workPromptText(work);
  const empty = '（无）';
  return [
    { label: '作者', value: work.author_nickname || empty },
    { label: '模型', value: work.model_name || work.model || empty },
    { label: '尺寸', value: work.width + '×' + work.height },
    { label: '步数', value: String(work.steps) },
    { label: 'CFG', value: String(work.cfg) },
    { label: '采样器', value: work.sampler || empty },
    { label: '调度器', value: work.scheduler || empty },
    { label: '降噪', value: String(work.denoise) },
    { label: '种子', value: String(work.seed) },
    { label: '生成时间', value: formatTime(work.source_created_at) },
    { label: '通过时间', value: formatTime(work.approved_at) },
    { label: '正向提示词', value: prompts.positive || empty },
    { label: '负向提示词', value: prompts.negative || empty },
  ];
}

/**
 * 作品 → 高级模式表单值（与 detail.js 的 `reuseFormValues` 同形，页面回填只有一份实现）。
 * 隐藏提示词时不回填提示词（也不塞服务端强制词），其余参数照常回填——种子保留原值。
 */
export function workReuseValues(work) {
  const prompts = workPromptText(work);
  const hidden = work.hide_prompt === true;
  return {
    mode: 'advanced',
    prompt: hidden ? '' : (prompts.positive || ''),
    model: work.model || '',
    negativePrompt: hidden ? '' : (prompts.negative || ''),
    customSize: true,
    customWidth: String(work.width),
    customHeight: String(work.height),
    seed: String(work.seed),
    steps: String(work.steps),
    cfg: String(work.cfg),
    denoise: String(work.denoise),
    samplerName: work.sampler || '',
    scheduler: work.scheduler || '',
  };
}

/** 地址栏里的 `?reuse_work=<id>`：只认正整数作品 id，其余一律当作没有。 */
export function reuseWorkId(search) {
  const raw = new URLSearchParams(search || '').get('reuse_work');
  if (raw === null || !/^\d+$/.test(raw)) {
    return null;
  }
  const id = Number(raw);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

/** 弹窗里的一句降级文案：404 = 已下架 / 从未通过，401 = 会话过期（页面弹登录框）。 */
export function workDetailErrorText(err) {
  if (err && err.status === 404) {
    return '这件作品已下架或不存在。';
  }
  if (err && err.status === 401) {
    return '登录后才能复用参数或下架作品。';
  }
  if (err && err.status === 403) {
    return '你没有权限下架这件作品。';
  }
  if (err && err.status === 400) {
    return err.message || '下架请求有误，请检查理由。';
  }
  return '作品详情加载失败，请稍后再试。';
}

/** 把作品写进弹窗的元素组；`options.isAdmin(work)` 决定「强制下架」是否出现。 */
export function renderWorkDetail(work, els, options) {
  const doc = options.doc || globalThis.document;
  const isOwner = work.is_owner === true;
  const isAdmin = Boolean(options.isAdmin && options.isAdmin(work));

  els.img.hidden = false;
  els.img.src = work.image_url;
  els.img.alt = '作品 ' + work.id;

  els.title.textContent = work.title;
  els.description.textContent = work.description || '';
  els.description.hidden = !work.description;

  els.meta.replaceChildren();
  workMetaRows(work).forEach(function (row) {
    const term = doc.createElement('dt');
    term.textContent = row.label;
    const value = doc.createElement('dd');
    value.textContent = row.value;
    els.meta.appendChild(term);
    els.meta.appendChild(value);
  });

  els.reuse.hidden = false;
  // AC：提示词隐藏时「复用」置灰（没有提示词就没有可复用的参数），并给出原因。
  els.reuse.disabled = work.hide_prompt === true;
  els.offline.hidden = !isOwner;
  els.offline.disabled = false;
  // 管理员自己的作品走「下架作品」就够：两个入口同时出现只会让人犹豫点哪个。
  els.force.hidden = !isAdmin || isOwner;
  els.force.disabled = false;
  els.reasonBox.hidden = true;
  els.reasonInput.value = '';
  showStatus(els, work.hide_prompt === true ? '作者未公开参数，无法复用。' : '', 'muted');
}

/** 弹窗骨架：页面只放一个空的 `<dialog id="work-detail-dialog">`，内容与行为都归本模块。 */
export function buildWorkDetailContent(dialog, doc = globalThis.document) {
  dialog.replaceChildren();

  const title = doc.createElement('h2');
  title.textContent = '作品详情';

  const status = doc.createElement('p');
  status.className = 'muted';
  status.setAttribute('role', 'status');

  const img = doc.createElement('img');
  img.className = 'detail-image';
  img.alt = '作品图片';
  img.hidden = true;

  const description = doc.createElement('p');
  description.className = 'muted';
  description.hidden = true;

  const meta = doc.createElement('dl');
  meta.className = 'detail-meta';

  const actions = doc.createElement('div');
  actions.className = 'detail-actions';

  const reuse = doc.createElement('button');
  reuse.type = 'button';
  reuse.className = 'btn btn--primary';
  reuse.textContent = '复用参数';

  const offline = doc.createElement('button');
  offline.type = 'button';
  offline.className = 'btn btn--danger';
  offline.textContent = '下架作品';
  offline.hidden = true;

  const force = doc.createElement('button');
  force.type = 'button';
  force.className = 'btn btn--danger';
  force.textContent = '强制下架';
  force.hidden = true;

  const close = doc.createElement('button');
  close.type = 'button';
  close.className = 'btn';
  close.textContent = '关闭';

  actions.appendChild(reuse);
  actions.appendChild(offline);
  actions.appendChild(force);
  actions.appendChild(close);

  // 强制下架的理由是必填项：输入框与确认按钮平时收起，点「强制下架」才出现。
  const reasonBox = doc.createElement('div');
  reasonBox.className = 'form';
  reasonBox.hidden = true;

  const reasonLabel = doc.createElement('label');
  reasonLabel.textContent = '强制下架理由（必填，最多 200 字）';
  reasonLabel.setAttribute('for', 'work-offline-reason');

  const reasonInput = doc.createElement('input');
  reasonInput.type = 'text';
  reasonInput.id = 'work-offline-reason';
  reasonInput.maxLength = 200;

  const reasonConfirm = doc.createElement('button');
  reasonConfirm.type = 'button';
  reasonConfirm.className = 'btn btn--danger';
  reasonConfirm.textContent = '确认强制下架';

  reasonBox.appendChild(reasonLabel);
  reasonBox.appendChild(reasonInput);
  reasonBox.appendChild(reasonConfirm);

  dialog.appendChild(title);
  dialog.appendChild(status);
  dialog.appendChild(img);
  dialog.appendChild(description);
  dialog.appendChild(meta);
  dialog.appendChild(actions);
  dialog.appendChild(reasonBox);

  return {
    title: title,
    status: status,
    img: img,
    description: description,
    meta: meta,
    reuse: reuse,
    offline: offline,
    force: force,
    close: close,
    reasonBox: reasonBox,
    reasonInput: reasonInput,
    reasonConfirm: reasonConfirm,
  };
}

/**
 * 挂一个作品详情弹窗，返回 `{open, close, elements}`。
 *
 * `options.loadDetail(id)` / `options.offline(id)` / `options.forceOffline(id, reason)` 由页面
 * 注入（api.js 的函数）；`options.confirmOffline(work)` 做二次确认（页面用 `window.confirm`）；
 * `options.onReuse(work)` 在关窗之后调用，页面负责跳到文生图页高级模式；
 * `options.onOffline(work)` 供页面刷新自己的列表。
 */
export function mountWorkDetailDialog(dialog, options) {
  const doc = options.doc || globalThis.document;
  const els = buildWorkDetailContent(dialog, doc);
  let current = null;
  let offlineBusy = false;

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
    els.title.textContent = '';
    els.description.textContent = '';
    els.description.hidden = true;
    els.meta.replaceChildren();
    els.reuse.hidden = true;
    els.offline.hidden = true;
    els.force.hidden = true;
    els.reasonBox.hidden = true;
    els.reasonInput.value = '';
    showStatus(els, '', 'muted');
  }

  async function open(id) {
    reset();
    showStatus(els, '加载中…', 'muted');
    openDialog();
    try {
      current = await options.loadDetail(id);
      renderWorkDetail(current, els, { doc: doc, isAdmin: options.isAdmin });
    } catch (err) {
      current = null;
      showStatus(els, workDetailErrorText(err), 'bad');
    }
  }

  els.close.addEventListener('click', close);

  // 图取不到（恰好被下架 / 清理）时不装死：把入口全部收起，只留下一句可读的说明。
  els.img.addEventListener('error', function () {
    if (!current) {
      return;
    }
    els.img.hidden = true;
    els.reuse.hidden = true;
    els.offline.hidden = true;
    els.force.hidden = true;
    showStatus(els, '作品图片已不可用。', 'bad');
  });

  els.reuse.addEventListener('click', function () {
    // 隐藏提示词的作品没有可复用的参数（按钮已置灰，这里再兜一层防脚本/假节点触发）。
    if (!current || current.hide_prompt === true) {
      return;
    }
    const work = current;
    close();
    if (options.onReuse) {
      options.onReuse(work);
    }
  });

  els.offline.addEventListener('click', async function () {
    if (!current || offlineBusy) {
      return;
    }
    // AC：作者自行下架要二次确认（确认文案在页面里，模块不替用户做决定）。
    if (options.confirmOffline && !options.confirmOffline(current)) {
      return;
    }
    const work = current;
    offlineBusy = true;
    els.offline.disabled = true;
    try {
      const updated = await options.offline(work.id);
      showStatus(els, '已下架：作品墙与详情都不再显示它。', 'ok');
      if (options.onOffline) {
        options.onOffline(updated);
      }
    } catch (err) {
      showStatus(els, workDetailErrorText(err), 'bad');
    } finally {
      offlineBusy = false;
      els.offline.disabled = false;
    }
  });

  els.force.addEventListener('click', function () {
    if (!current) {
      return;
    }
    els.reasonBox.hidden = false;
    if (typeof els.reasonInput.focus === 'function') {
      els.reasonInput.focus();
    }
  });

  els.reasonConfirm.addEventListener('click', async function () {
    if (!current || offlineBusy) {
      return;
    }
    const reason = String(els.reasonInput.value || '').trim();
    if (!reason) {
      showStatus(els, '强制下架必须填写理由。', 'bad');
      return;
    }
    if (reason.length > 200) {
      showStatus(els, '下架理由不能超过 200 个字符。', 'bad');
      return;
    }
    const work = current;
    offlineBusy = true;
    els.reasonConfirm.disabled = true;
    try {
      const updated = await options.forceOffline(work.id, reason);
      els.reasonBox.hidden = true;
      showStatus(els, '已强制下架：理由会写进作者的消息。', 'ok');
      if (options.onOffline) {
        options.onOffline(updated);
      }
    } catch (err) {
      showStatus(els, workDetailErrorText(err), 'bad');
    } finally {
      offlineBusy = false;
      els.reasonConfirm.disabled = false;
    }
  });

  return { open: open, close: close, elements: els };
}
