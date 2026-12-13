// 资产（#71）：把自产图标记成「可再次使用」。
//
// 页面只依赖这里的判定与文案，不各写一套：
// - 加入资产的入口判定与详情入口同一套（必须有图片 id、且不是命中审核的占位图）；
// - 按钮文案只有一份：已在资产里显示「已在资产」并禁用，否则「加入资产」；
// - 空态与失败文案（尤其是 `E_ASSET_FULL`）也集中在这里，页面不解析错误体结构。
//
// 抽成模块是为了 tests/test_static_js.py 能用 node 真跑（#20/#71）。

/**
 * 加入资产的入口判定：与 `gallery.canOpenDetail` 同一条红线——命中审核的图没有 id，
 * 服务端也不会收（资产端点按"不存在"回 404），所以页面不给按钮。
 */
export function canAddToAsset(image) {
  if (!image || image.blocked === true) {
    return false;
  }
  return image.id !== null && image.id !== undefined;
}

/** 加入资产按钮的唯一文案：已在资产里时按钮保持可见但禁用（让用户知道为什么点不动）。 */
export function assetButtonLabel(inAsset) {
  return inAsset ? '已在资产' : '加入资产';
}

/** 资产面板的空态：游客先看到"登录后查看"，登录后给行动建议。 */
export function assetEmptyMessage(signedIn) {
  if (!signedIn) {
    return '登录后查看';
  }
  return '还没有资产：在历史或收藏里点「加入资产」。';
}

/** 加入资产失败时的一句话：配额满了给明确指引，过期图与其它错误交给后端文案。 */
export function assetErrorText(err) {
  if (err && err.code === 'E_ASSET_FULL') {
    return '资产已达上限，请先在资产面板里移出一些图片。';
  }
  if (err && err.code === 'E_IMAGE_GONE') {
    return '这张图已过期，无法加入资产。';
  }
  return (err && err.message) || '加入资产失败，请稍后再试。';
}

/** 移出资产失败时的一句话（移出不删图，所以主要失败原因是"这张图已经不在了"）。 */
export function removeAssetErrorText(err) {
  if (err && err.status === 404) {
    return '这张图不在资产里了。';
  }
  return (err && err.message) || '移出资产失败，请稍后再试。';
}

/**
 * 同一张图在多个列表里出现时，加入 / 移出资产之后一起改标记（历史 / 收藏 / 资产面板共用）。
 * 原地改并返回同一个数组：调用方随后按自己的方式重画。
 */
export function applyAssetFlag(images, imageId, inAsset) {
  images.forEach(function (item) {
    if (item.id === imageId) {
      item.in_asset = inAsset;
    }
  });
  return images;
}