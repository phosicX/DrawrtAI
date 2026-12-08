// 刷新页面后还能看到同一个任务（#35）：任务号放在地址栏的 `?task=` 里。
//
// 任务状态在服务端内存里（ADR-0001），拿到任务号就能查；但页面刷新会丢掉 JS 里的变量，
// 所以把任务号写进 URL，刷新时读回来重新轮询——否则「刷新后改写结果仍然可见」无从谈起。
//
// 这里只做查询串的纯字符串处理（URLSearchParams），不碰 location / history，
// 好让 tests/test_static_js.py 用 node 直接跑：内联在页面里的同类代码只能被 grep。

const PARAM = 'task';

/** 从 `location.search` 里取任务号；没有、空白或不是字符串时返回 null。 */
export function taskIdFromSearch(search) {
  if (typeof search !== 'string' || search === '') {
    return null;
  }
  const value = new URLSearchParams(search).get(PARAM);
  if (typeof value !== 'string') {
    return null;
  }
  const id = value.trim();
  return id === '' ? null : id;
}

/** 把任务号写进查询串（保留其它参数）；`taskId` 为空时删掉它。 */
export function searchWithTask(search, taskId) {
  const params = new URLSearchParams(typeof search === 'string' ? search : '');
  if (taskId) {
    params.set(PARAM, taskId);
  } else {
    params.delete(PARAM);
  }
  const query = params.toString();
  return query === '' ? '' : '?' + query;
}

/**
 * 页面地址：pathname + 带任务号的查询串。
 *
 * 必须带上 pathname：`history.replaceState` 收到空字符串时**保留当前查询串**，
 * 只传 `searchWithTask(...)` 返回的 `''` 清不掉旧的 `?task=`（#35 的自愈会失效）。
 */
export function hrefWithTask(pathname, search, taskId) {
  const base = typeof pathname === 'string' && pathname !== '' ? pathname : '/';
  return base + searchWithTask(search, taskId);
}