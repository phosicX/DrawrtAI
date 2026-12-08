// 普通模式的改写结果：只读展示（#7）。
//
// 服务端把改写产物放在 `POST /api/generate` 的 202 响应里（`rewritten`），页面只负责填进
// 两个 readonly 文本框。抽成模块是为了让 tests/test_static_js.py 能用 node 真跑一遍——
// 内联在 index.html 里的渲染代码只能被 grep，改坏了测试也不会红。
//
// 这里**不**显示强制负向词：它由服务端静默追加，用户既看不到也覆盖不掉。

/** 响应体 → 要展示的字段；高级模式（没有 rewritten）或字段缺失时返回 null。 */
export function rewriteView(submitted) {
  const rewritten = submitted && submitted.rewritten;
  if (!rewritten || typeof rewritten.positive !== 'string') {
    return null;
  }
  const positive = rewritten.positive.trim();
  if (!positive) {
    return null;
  }
  const negative = typeof rewritten.negative === 'string' ? rewritten.negative.trim() : '';
  return { positive: positive, negative: negative, hasNegative: negative !== '' };
}

/**
 * 把改写结果填进只读区域；没有改写结果时整块收起。
 * `els` = `{panel, positive, negative, negativeRow}`，由页面提供（测试传假对象）。
 */
export function renderRewrite(submitted, els) {
  const view = rewriteView(submitted);
  if (!view) {
    els.panel.hidden = true;
    els.positive.value = '';
    els.negative.value = '';
    if (els.negativeRow) {
      els.negativeRow.hidden = true;
    }
    return null;
  }
  els.panel.hidden = false;
  els.positive.value = view.positive;
  els.negative.value = view.negative;
  if (els.negativeRow) {
    els.negativeRow.hidden = !view.hasNegative;
  }
  return view;
}