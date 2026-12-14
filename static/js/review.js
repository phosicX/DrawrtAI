// 管理端的发布审批（#74）：待审卡片、审阅详情与拒绝理由校验。
//
// 只做视图与本地校验：取数、审批请求和弹窗开关都在 admin.html 里，模块不 fetch。
// 审批面只认**投稿快照**（后端 `submission` 详情），不回头读源图；提示词被隐藏时
// 后端给的是 null，这里显示「作者未公开」，而不是去猜。
//
// 红线：管理端只展示待审投稿的审阅副本，没有按用户浏览图库的入口（ADR-0007 §5）。

import { formatTime } from './format.js';

export const REJECT_REASON_MAX = 200;

/** 返回 '' 表示可用，否则是给管理员看的一句话；与后端 `review_reason_problem` 同口径。 */
export function rejectReasonProblem(reason) {
  const value = (reason || '').trim();
  if (!value) {
    return '拒绝必须填写理由';
  }
  if (value.length > REJECT_REASON_MAX) {
    return '拒绝理由最多 ' + REJECT_REASON_MAX + ' 个字符';
  }
  return '';
}

/** 一条待审投稿 → 队列卡片要显示的字段。 */
export function reviewCardView(submission) {
  return {
    id: submission.id,
    src: submission.image_url || null,
    alt: '投稿 ' + submission.id,
    title: submission.title,
    author: submission.author_nickname,
    caption: formatTime(submission.created_at) + ' · ' + submission.author_nickname,
    degraded: submission.text_degraded === true,
    degradedText: submission.text_degraded === true
      ? '提交时云端复核不可用，文本未经云端复核，请人工确认。'
      : '',
  };
}

/**
 * 把待审队列画成卡片列表；`actions.onOpen(id)` 由页面提供（打开详情弹窗）。
 * `doc` 只为测试注入假 document。
 */
export function renderReviewCards(submissions, container, actions, doc = globalThis.document) {
  container.replaceChildren();
  (submissions || []).forEach(function (submission) {
    const view = reviewCardView(submission);
    const figure = doc.createElement('figure');
    figure.className = 'card gallery-card';

    if (view.src) {
      const img = doc.createElement('img');
      img.src = view.src;
      img.alt = view.alt;
      img.loading = 'lazy';
      figure.appendChild(img);
    }

    const title = doc.createElement('figcaption');
    title.textContent = view.title;
    figure.appendChild(title);

    const meta = doc.createElement('p');
    meta.className = 'muted';
    meta.textContent = view.caption;
    figure.appendChild(meta);

    if (view.degraded) {
      const warning = doc.createElement('p');
      warning.className = 'bad';
      warning.textContent = view.degradedText;
      figure.appendChild(warning);
    }

    const open = doc.createElement('button');
    open.type = 'button';
    open.className = 'btn btn--primary';
    open.textContent = '审阅';
    open.addEventListener('click', function () {
      if (actions && actions.onOpen) {
        actions.onOpen(view.id);
      }
    });
    figure.appendChild(open);

    container.appendChild(figure);
  });
}

/**
 * 审阅详情要展示的全部字段：作者 / 标题 / 描述 + 投稿时的生成元数据快照。
 * 顺序固定，隐藏提示词时明确写「作者未公开」（后端不会给出提示词，这里也不猜）。
 */
export function reviewDetailRows(submission) {
  const hidden = submission.hide_prompt === true;
  const prompt = hidden ? '作者未公开' : (submission.prompt || '（无）');
  const negative = hidden ? '作者未公开' : (submission.negative_prompt || '（无）');
  return [
    { label: '作者', value: submission.author_nickname },
    { label: '标题', value: submission.title },
    { label: '描述', value: submission.description || '（无）' },
    { label: '模型', value: submission.model_name },
    { label: '尺寸', value: submission.width + '×' + submission.height },
    { label: '步数', value: String(submission.steps) },
    { label: 'CFG', value: String(submission.cfg) },
    { label: '采样器', value: submission.sampler },
    { label: '调度器', value: submission.scheduler },
    { label: '降噪', value: String(submission.denoise) },
    { label: '种子', value: String(submission.seed) },
    { label: '正向提示词', value: prompt },
    { label: '负向提示词', value: negative },
    { label: '生成时间', value: formatTime(submission.source_created_at) },
  ];
}

/**
 * 把一条投稿的详情写进弹窗元素：`image`（审阅图）、`meta`（dl）、`status`（提示行）。
 * 审阅图不存在时收起图片（只有 pending 有图，见 ADR-0007 §5）。
 */
export function renderReviewDetail(submission, els, doc = globalThis.document) {
  if (els.image) {
    if (submission.image_url) {
      els.image.src = submission.image_url;
      els.image.alt = '投稿 ' + submission.id + ' 的审阅图';
      els.image.hidden = false;
    } else {
      els.image.src = '';
      els.image.hidden = true;
    }
  }

  if (els.meta) {
    els.meta.replaceChildren();
    reviewDetailRows(submission).forEach(function (row) {
      const term = doc.createElement('dt');
      term.textContent = row.label;
      const value = doc.createElement('dd');
      value.textContent = row.value;
      els.meta.appendChild(term);
      els.meta.appendChild(value);
    });
  }

  if (els.status) {
    const degraded = submission.text_degraded === true;
    els.status.textContent = degraded
      ? '提交时云端复核不可用：这条投稿的文本未经云端复核，请人工确认。'
      : '';
    els.status.className = degraded ? 'bad' : 'muted';
  }
}