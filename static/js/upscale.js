// 4 倍超分的界面口径（#72，ADR-0008）：入口判定、按钮与两句文案都只有这一份。
//
// 判定与"可不可以超分"一样只看**服务端**给的字段：`upscalable` 由后端按 `image.kind` 算好
// （超分产物永远 false），前端不自己推导 kind / 父指针，免得两处口径漂移。
// 放进模块是为了 tests/test_static_js.py 能用 node 真跑（与 results.js / gallery.js 同一个理由）。
//
// 五处入口共用它：文生图结果区（results.js）、历史与收藏（gallery.js）、详情弹层（detail.js）；
// 资产面板（#71）落地时直接调 `canUpscale` / `upscaleButton`，不要另写一份判定。

/** 能不能对这张图发起超分：必须落过库、不是命中占位图、且服务端说它可超分。 */
export function canUpscale(image) {
  if (!image || image.blocked === true) {
    return false;
  }
  if (image.upscalable !== true) {
    return false;
  }
  return image.id !== null && image.id !== undefined;
}

/**
 * 这个提交结果是不是"之前就超分过"：`image_id` 非空即为已有产物。
 * 页面靠它决定"直接打开产物"还是"等任务"——只在这里判一次，三处入口不再各抄一段 `!== null`。
 */
export function hasProduct(result) {
  return Boolean(result) && result.image_id !== null && result.image_id !== undefined;
}

/** 这张图（详情 / 卡片）是不是已经有超分产物：`upscale_image_id` 非空即为有。 */
export function hasUpscaleProduct(image) {
  const productId = image ? image.upscale_image_id : null;
  return productId !== null && productId !== undefined;
}

/** 按钮文案：源图已经有产物时，主要动作变成「看它」，而不是再提交一次。 */
export function upscaleButtonLabel(image) {
  return hasUpscaleProduct(image) ? '查看超分产物' : '超分 4 倍';
}

/** 「超分 4 倍」按钮的唯一构造：结果区 / 历史 / 收藏 / 详情都用它。 */
export function upscaleButton(doc, imageId, onUpscale) {
  const button = doc.createElement('button');
  button.type = 'button';
  button.className = 'btn';
  button.textContent = upscaleButtonLabel(null);
  button.addEventListener('click', function () {
    onUpscale(imageId);
  });
  return button;
}

/**
 * 提交后的那一句：区分"新排了任务"与"之前就超分过"。
 * 后者是幂等（ADR-0008 决定 3），页面不该再说"正在排队"——那会让人以为又跑了一遍。
 */
export function upscaleSubmittedText(result) {
  if (hasProduct(result)) {
    return '这张图已经超分过了（图片 #' + result.image_id + '），不会重复跑。';
  }
  return '已提交超分任务，正在排队…';
}

/** 任务结束后的那一句：页面拿得到产物 id 时用它，拿不到就退化成状态名。 */
export function upscaleDoneText(task) {
  if (!task) {
    return '超分结束。';
  }
  if (task.status === 'completed') {
    const image = task.images && task.images[0];
    return image && image.id !== null && image.id !== undefined
      ? '超分完成：新图 #' + image.id + '（4 倍，展示图看这里，下载是原尺寸 PNG）。'
      : '超分完成。';
  }
  if (task.error) {
    return '超分失败：' + task.error.code + (task.error.message ? ' — ' + task.error.message : '');
  }
  return '超分没有完成（' + task.status + '）。';
}
