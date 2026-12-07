// 生成结果的渲染层：只做 DOM 构造，不拼 URL、不碰 innerHTML。
//
// 抽成模块是为了让 tests/test_static_js.py 能用 node 真跑一遍（#20）——页面里内联的
// 渲染代码只能被 grep，改坏了测试也不会红。

/** 把 API 的一张图翻译成 DOM 需要的字段。命中图的 url 由 API 给成占位图。 */
export function imageView(image) {
  return {
    // 直接用 API 的 url：命中时它就是 /censored.jpg，页面绝不自己拼取图地址（#14）。
    src: image.url,
    alt: image.blocked ? 'CENSORED 占位图' : '生成结果 ' + (image.index + 1),
    caption: image.blocked ? '已拦截' : '第 ' + (image.index + 1) + ' 张',
    downloadHref: image.download_url || null,
  };
}

/** 清空容器并逐张渲染。`doc` 只为测试注入假 document，页面里不传。 */
export function renderImages(task, container, doc = globalThis.document) {
  container.replaceChildren();
  task.images.forEach(function (image) {
    const view = imageView(image);
    const figure = doc.createElement('figure');
    const img = doc.createElement('img');
    img.src = view.src;
    img.alt = view.alt;

    // 图片 TTL 到期后这个地址返回 410，浏览器拿到的是 JSON，<img> 只剩一个坏图标。
    // 与其留个坏链接，不如换成一句明确的话，并把同样取不到的下载入口一起收起（#4）。
    const notice = doc.createElement('p');
    notice.textContent = '图片已过期或不可用，请重新生成';
    notice.hidden = true;
    let link = null;
    img.addEventListener('error', function () {
      img.hidden = true;
      notice.hidden = false;
      if (link) {
        link.hidden = true;
      }
    });

    const caption = doc.createElement('figcaption');
    caption.textContent = view.caption;
    if (view.downloadHref) {
      link = doc.createElement('a');
      link.href = view.downloadHref;
      link.textContent = '下载 PNG';
      caption.appendChild(doc.createTextNode(' · '));
      caption.appendChild(link);
    }
    figure.appendChild(img);
    figure.appendChild(notice);
    figure.appendChild(caption);
    container.appendChild(figure);
  });
}