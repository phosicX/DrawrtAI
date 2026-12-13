// 投稿（#73）：把资产里的一张图送去审批，并管理自己的投稿。
//
// 可测口径与 gallery.js 一致：判定 / 文案 / 卡片视图都是纯函数，DOM 只在 render* 里创建，
// 全部 textContent，不拼 HTML 字符串。页面只负责拉数据与注入按钮回调。
//
// 状态机（ADR-0007 §4）：pending → approved | rejected；作者只能 pending → withdrawn。
// 被拒后要改标题或描述才能重投；同一资产累计被拒 3 次后锁定——这些规则由服务端执行，
// 前端只把 `E_SUBMIT_LIMIT.detail.reason` 翻成人话。

export const TITLE_MAX = 40;
export const DESCRIPTION_MAX = 300;

const STATUS_TEXT = {
  pending: '待审',
  approved: '已上架',
  rejected: '已拒绝',
  withdrawn: '已撤回',
  offline: '已下架'
};

/** 投稿状态的展示文案；未知状态原样显示，不假装认识。 */
export function statusLabel(status) {
  return STATUS_TEXT[status] || String(status || '');
}

/** 只有待审的投稿能由作者撤回（已撤回的重复撤回由服务端幂等处理，前端不显示按钮）。 */
export function canWithdraw(status) {
  return status === 'pending';
}

/** 表单校验：标题必填且 ≤40；描述选填且 ≤300。返回第一条问题或空串。 */
export function submissionProblem(title, description) {
  const cleanTitle = String(title || '').trim();
  const cleanDescription = String(description || '').trim();
  if (!cleanTitle) {
    return '请给作品起一个标题。';
  }
  if (cleanTitle.length > TITLE_MAX) {
    return '标题最多 ' + TITLE_MAX + ' 个字。';
  }
  if (cleanDescription.length > DESCRIPTION_MAX) {
    return '描述最多 ' + DESCRIPTION_MAX + ' 个字。';
  }
  return '';
}

/** 服务端拒绝投稿时的用户文案：按错误码 / reason 分支，不解析 message 字符串。 */
export function submissionErrorText(err) {
  if (!err) {
    return '投稿失败，请稍后再试。';
  }
  if (err.code === 'E_SUBMIT_LIMIT') {
    const reason = err.detail && err.detail.reason;
    if (reason === 'pending') {
      return '待审的投稿太多了：先等审批，或撤回一条再投。';
    }
    if (reason === 'approved') {
      return '已上架的作品已达上限，暂时不能再投稿。';
    }
    if (reason === 'duplicate') {
      return '这张图已经投过稿了：等它审完，或先撤回待审的那条。';
    }
    if (reason === 'locked') {
      return '这张图已被拒绝 3 次，不能再投稿了。换一张图试试。';
    }
    if (reason === 'attempts') {
      return '这张图投稿次数已达上限，不能再投了。换一张图试试。';
    }
    return '投稿数量已达上限，或这张图已被锁定。';
  }
  if (err.code === 'E_BLOCKED_TEXT') {
    return '标题或描述未通过文本审核，请换一种说法。';
  }
  if (err.code === 'E_ACCOUNT_FROZEN') {
    return '账号已冻结，只能查看，不能投稿。';
  }
  if (err.code === 'E_FORBIDDEN') {
    return '管理员账号不能投稿。';
  }
  return err.message || '投稿失败，请稍后再试。';
}

/** 资产卡片上的投稿入口是否可用：只有资产列表里的图才给入口。 */
export function assetPickerView(asset) {
  return {
    id: asset.id,
    url: asset.url,
    label: '投稿这张'
  };
}

/** 一条投稿的卡片视图：状态、审核副本、能否撤回、降级标记都在这里决定。 */
export function submissionCardView(item) {
  return {
    id: item.id,
    title: item.title,
    description: item.description || '',
    status: item.status,
    statusText: statusLabel(item.status),
    statusClass: 'status status--' + item.status,
    url: item.url,
    assetId: item.asset_id,
    attemptNo: item.attempt_no,
    hidePrompt: item.hide_prompt === true,
    textDegraded: item.text_degraded === true,
    degradedText: item.text_degraded
      ? '这条投稿提交时云端复核不可用，审批页会标出。'
      : '',
    reason: item.status === 'rejected' || item.status === 'offline'
      ? (item.reason || '未填写原因')
      : '',
    reasonLabel: item.status === 'offline' ? '下架原因：' : '拒绝原因：',
    canWithdraw: canWithdraw(item.status)
  };
}

/** 空态：未登录先请登录；登录后没有资产 / 投稿时各说各的下一步。 */
export function emptyText(kind, signedIn) {
  if (!signedIn) {
    return '登录后才能查看自己的资产与投稿。';
  }
  if (kind === 'assets') {
    return '资产还是空的：去用户空间的「资产」里先加入几张图。';
  }
  return '还没有投稿：从下面资产里选一张，写上标题就能送审。';
}

function makeImage(doc, url, alt) {
  const image = doc.createElement('img');
  image.src = url;
  image.alt = alt;
  image.loading = 'lazy';
  return image;
}

/** 把一条投稿渲染成卡片：图片、标题/描述、状态、拒绝原因、撤回按钮。 */
export function renderSubmissionCards(items, container, handlers, doc) {
  const documentRef = doc || globalThis.document;
  const callbacks = handlers || {};
  container.replaceChildren();
  items.forEach(function (item) {
    const view = submissionCardView(item);
    const card = documentRef.createElement('article');
    card.className = 'card gallery-card submission-card';
    card.appendChild(makeImage(documentRef, view.url, view.title));

    const title = documentRef.createElement('h3');
    title.textContent = view.title;
    card.appendChild(title);

    if (view.description) {
      const description = documentRef.createElement('p');
      description.className = 'muted';
      description.textContent = view.description;
      card.appendChild(description);
    }

    const status = documentRef.createElement('p');
    status.className = view.statusClass;
    status.textContent = view.statusText + (view.attemptNo > 1 ? '（第 ' + view.attemptNo + ' 次）' : '');
    card.appendChild(status);

    if (view.degradedText) {
      const degraded = documentRef.createElement('p');
      degraded.className = 'bad';
      degraded.textContent = view.degradedText;
      card.appendChild(degraded);
    }
    if (view.reason) {
      const reason = documentRef.createElement('p');
      reason.className = 'bad';
      reason.textContent = view.reasonLabel + view.reason;
      card.appendChild(reason);
    }
    if (view.canWithdraw) {
      const withdraw = documentRef.createElement('button');
      withdraw.type = 'button';
      withdraw.className = 'btn';
      withdraw.textContent = '撤回';
      withdraw.addEventListener('click', function () {
        if (callbacks.onWithdraw) {
          callbacks.onWithdraw(view.id);
        }
      });
      card.appendChild(withdraw);
    }
    container.appendChild(card);
  });
}

/** 资产墙：每张图一个「投稿这张」按钮，点了打开投稿表单。 */
export function renderAssetChoices(assets, container, handlers, doc) {
  const documentRef = doc || globalThis.document;
  const callbacks = handlers || {};
  container.replaceChildren();
  assets.forEach(function (asset) {
    const view = assetPickerView(asset);
    const card = documentRef.createElement('article');
    card.className = 'card gallery-card asset-card';
    card.appendChild(makeImage(documentRef, view.url, '资产图片'));
    const button = documentRef.createElement('button');
    button.type = 'button';
    button.className = 'btn btn--primary';
    button.textContent = view.label;
    button.addEventListener('click', function () {
      if (callbacks.onPick) {
        callbacks.onPick(view.id);
      }
    });
    card.appendChild(button);
    container.appendChild(card);
  });
}
