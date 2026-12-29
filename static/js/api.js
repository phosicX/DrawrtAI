// 账号相关的 HTTP 封装（#47）。页面只依赖这里，不自己拼 fetch 与错误体。
//
// 约定：后端所有业务错误都是 `{error: {code, message, detail?}}`；这里统一抛 ApiError，
// 调用方按 `err.code` 分支（例如 401 → 弹登录框），不解析文案。

import { isTerminal } from './queue.js';

/** 业务错误：`code` 是后端错误码（E_AUTH_REQUIRED / E_LOGIN_FAILED / …）。 */
export class ApiError extends Error {
  constructor(code, message, status, detail) {
    super(message || code || '请求失败');
    this.name = 'ApiError';
    this.code = code || 'E_BAD_REQUEST';
    this.status = status;
    // `detail` 是后端错误体里的结构化提示（例如 E_SUBMIT_LIMIT.reason），调用方按它分支。
    this.detail = detail || null;
  }
}

function parseError(status, data) {
  const error = data && data.error ? data.error : {};
  return new ApiError(error.code, error.message, status, error.detail);
}

/** 发一次 JSON 请求，永远返回 `{ok, status, data}`；网络异常照常抛出。 */
export async function requestJson(path, options) {
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch (err) {
    data = null;
  }
  return { ok: response.ok, status: response.status, data: data };
}

function jsonBody(payload) {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  };
}

/** 当前登录用户；没登录返回 null（401 在这里是正常状态，不是异常）。 */
export async function currentUser() {
  const result = await requestJson('/api/auth/me');
  if (result.status === 401) {
    return null;
  }
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

export async function login(email, password) {
  const result = await requestJson('/api/auth/login', jsonBody({ email: email, password: password }));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

export async function register(email, password, nickname) {
  const payload = { email: email, password: password };
  if (nickname) {
    payload.nickname = nickname;
  }
  const result = await requestJson('/api/auth/register', jsonBody(payload));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

export async function logout() {
  await requestJson('/api/auth/logout', { method: 'POST' });
}

/** 提交生成。未登录时抛 `status === 401` 的 ApiError，调用方据此弹登录框。 */
export async function submitGeneration(payload) {
  const result = await requestJson('/api/generate', jsonBody(payload));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

export async function changeNickname(nickname) {
  const result = await requestJson('/api/account', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nickname: nickname })
  });
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

export async function changePassword(currentPassword, newPassword) {
  const result = await requestJson('/api/account/password', jsonBody({
    current_password: currentPassword,
    new_password: newPassword
  }));
  if (!result.ok) {
    throw parseError(result.status, result.data);
  }
}

/**
 * 注销账号（#49 / #96）：硬删除，需要当前密码 + 确认词「删除」（去首尾空白后严格相等）。
 * 成功是 204、后端同时清 cookie；冻结账号也能调。失败按 `err.code` 分支
 * （`E_LOGIN_FAILED` = 密码不对，`E_BAD_REQUEST` = 确认词不对）。
 */
export async function deleteAccount(password, confirmation) {
  const result = await requestJson('/api/account/delete', jsonBody({
    password: password,
    confirmation: confirmation
  }));
  if (!result.ok) {
    throw parseError(result.status, result.data);
  }
}

// ---- 历史与收藏（#50）：图片 id 是唯一的取图 / 收藏 / 删除凭据 ----

/** 一页历史 / 收藏（最新在前）。`before` 是上一页的 next_cursor；返回 `{images, next_cursor}`。 */
export async function listImages(scope, limit, before) {
  const query = new URLSearchParams();
  query.set('scope', scope || 'history');
  query.set('limit', String(limit || 30));
  if (before) {
    query.set('before', String(before));
  }
  const result = await requestJson('/api/images?' + query.toString());
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/** 收藏 / 取消收藏（幂等）。返回开关之后这张图的卡片字段。 */
export async function setFavorite(id, favorited) {
  const result = await requestJson(
    '/api/images/' + encodeURIComponent(id) + '/favorite',
    { method: favorited ? 'PUT' : 'DELETE' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.image;
}

/** 删除图片（行 + 文件立刻没；收藏也一起没）。 */
export async function deleteImage(id) {
  const result = await requestJson('/api/images/' + encodeURIComponent(id), { method: 'DELETE' });
  if (!result.ok) {
    throw parseError(result.status, result.data);
  }
}

/** 图片详情与生成参数（#52）。返回 `{id, url, download_url, …, prompt, seed, …}`。 */
export async function imageDetail(id) {
  const result = await requestJson(
    '/api/images/' + encodeURIComponent(id) + '/detail'
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.image;
}

// ---- 资产（#71）：加入幂等、移出只摘标记；三个端点都只认属主 ----

/** 当前在资产里的图，最新加入在前；返回 `{id, url, …, added_at}` 的数组。 */
export async function listAssets() {
  const result = await requestJson('/api/assets');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.assets;
}

/** 加入资产（幂等）。已在资产里时原样返回那一项，不新增条目。 */
export async function addAsset(id) {
  const result = await requestJson('/api/assets/' + encodeURIComponent(id), { method: 'PUT' });
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.asset;
}

/** 移出资产：只摘标记，图仍在历史里（并重新受保留期约束）。 */
export async function removeAsset(id) {
  const result = await requestJson('/api/assets/' + encodeURIComponent(id), { method: 'DELETE' });
  if (!result.ok) {
    throw parseError(result.status, result.data);
  }
}

// ---- 超分（#72）：产物是一张新图；已有产物时直接返回它的 id ----

/**
 * 4 倍超分。返回 `{task_id, image_id, queue_position, estimated_wait_s}`：
 * `image_id` 非空 = 之前就超分过、直接给已有产物（幂等，不重复跑）；否则拿 `task_id` 轮询。
 */
export async function upscaleImage(id) {
  const result = await requestJson(
    '/api/images/' + encodeURIComponent(id) + '/upscale',
    { method: 'POST' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/**
 * 轮询到终态并返回任务（#72 超分用）。页面里已有的 `pollTask` 会顺手渲染结果区，
 * 这里只回答"跑完没有"——弹窗那种只要结果的场景用它，不必再写一份轮询。
 * 终态判定复用 `queue.js` 的唯一实现，不在这里再抄一份状态表。
 */
export async function waitForTask(taskId) {
  while (true) {
    const result = await requestJson('/api/tasks/' + encodeURIComponent(taskId));
    if (!result.ok || !result.data) {
      throw parseError(result.status, result.data);
    }
    if (isTerminal(result.data.status)) {
      return result.data;
    }
    await new Promise(function (resolve) { setTimeout(resolve, 500); });
  }
}

// ---- 消息（#53）：只读，打开消息页即全部标已读；没有删除 / 清空接口 ----

/** 我的消息（最新在前）与未读数，返回 `{messages, unread}`。 */
export async function listMessages() {
  const result = await requestJson('/api/messages');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/** 未读数；失败抛 ApiError（导航用 `unreadForNav` 兜底成 0，不弹登录框）。 */
export async function unreadMessages() {
  const result = await requestJson('/api/messages/unread');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.unread || 0;
}

/** 导航角标用：已登录才请求；取不到按 0（导航不该因为一条多余请求整块消失）。 */
export async function unreadForNav(account) {
  if (!account) {
    return 0;
  }
  try {
    return await unreadMessages();
  } catch (err) {
    return 0;
  }
}

/** 打开消息页：把刚看到的消息 id 标成已读；返回剩余未读数（列表之后新到的仍算未读）。 */
export async function markMessagesRead(ids) {
  const result = await requestJson('/api/messages/read', jsonBody({ ids: ids || [] }));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

// ---- 投稿（#73）：只有资产里的自产图能投；同一资产同时只能有一条在审 / 已上架 ----

/** 我的投稿（最新在前）；每条带状态、源图地址（`/api/images/<image_id>`）与 `text_degraded`。 */
export async function listSubmissions() {
  const result = await requestJson('/api/submissions');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submissions;
}

/** 从资产投稿。成功返回 pending 行；配额 / 锁定 / 被拒后未改文案由调用方按 `err.code` 分支。 */
export async function createSubmission(payload) {
  const result = await requestJson('/api/submissions', jsonBody(payload));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submission;
}

/** 撤回自己的 pending 投稿；已撤回的重复请求也成功（幂等）。 */
export async function withdrawSubmission(id) {
  const result = await requestJson(
    '/api/submissions/' + encodeURIComponent(id) + '/withdraw',
    { method: 'POST' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submission;
}

// ---- 作品墙（#74）：公开列表；游客也能读，图片地址是作品自己的公开副本 ----

/**
 * 一页作品墙（通过时间倒序、每页 20）。返回 `{works, total, page, page_size}`；
 * 每个作品带 `image_url`（`/api/works/<id>/image`），公开面没有下载地址。
 */
export async function listWorks(page) {
  const query = '?page=' + encodeURIComponent(page || 1);
  const result = await requestJson('/api/works' + query);
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

// ---- 作品详情与下架（#75）：详情带元数据与（按隐藏标记的）提示词；下架立刻从公开面消失 ----

/** 单件作品的公开详情。已下架 / 未通过 / 不存在一律 404（非属主不区分）。 */
export async function workDetail(id) {
  const result = await requestJson('/api/works/' + encodeURIComponent(id));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.work;
}

/** 作者自行下架；没有理由，成功返回更新后的作品（`offline_at` 已有值）。 */
export async function offlineWork(id) {
  const result = await requestJson(
    '/api/works/' + encodeURIComponent(id) + '/offline',
    { method: 'POST' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.work;
}

/** 管理员强制下架：理由必填（服务端再判一次），成功返回更新后的作品。 */
export async function adminOfflineWork(id, reason) {
  const result = await requestJson(
    '/api/admin/works/' + encodeURIComponent(id) + '/offline',
    jsonBody({ reason: reason })
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.work;
}

// ---- 管理端（#51）：只有 admin 能调；非 admin / 冻结的 admin 一律 403 ----

/** 分页用户列表。返回 `{users, total, page, page_size}`。 */
export async function listUsers(page, pageSize) {
  const query = '?page=' + encodeURIComponent(page || 1) +
    '&page_size=' + encodeURIComponent(pageSize || 20);
  const result = await requestJson('/api/admin/users' + query);
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/** 冻结必须带原因；原因会写进用户的消息里。返回更新后的账号。 */
export async function freezeUser(id, reason) {
  const result = await requestJson(
    '/api/admin/users/' + encodeURIComponent(id) + '/freeze',
    jsonBody({ reason: reason })
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

export async function unfreezeUser(id) {
  const result = await requestJson(
    '/api/admin/users/' + encodeURIComponent(id) + '/unfreeze',
    { method: 'POST' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.user;
}

// ---- 发布审批（#74）：待审队列、审阅详情、通过 / 拒绝 ----

/** 待审投稿（最早提交的在前）。返回 `{submissions, total}`；列表不含提示词。 */
export async function listPendingSubmissions() {
  const result = await requestJson('/api/admin/submissions?status=pending');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/** 单条投稿的审阅详情（元数据快照；`image_url` 只在 pending 时有值）。 */
export async function reviewSubmission(id) {
  const result = await requestJson(
    '/api/admin/submissions/' + encodeURIComponent(id)
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submission;
}

/** 通过投稿；后端生成作品、移走审阅副本并发消息。 */
export async function approveSubmission(id) {
  const result = await requestJson(
    '/api/admin/submissions/' + encodeURIComponent(id) + '/approve',
    { method: 'POST' }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submission;
}

/** 拒绝投稿；理由必填（≤200 字），页面先校验一次，服务端仍会再判。 */
export async function rejectSubmission(id, reason) {
  const result = await requestJson(
    '/api/admin/submissions/' + encodeURIComponent(id) + '/reject',
    jsonBody({ reason: reason })
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.submission;
}

// ---- 词库（#105 / #108）：公开读，管理员增 / 改 / 软删 ----

/** 全部启用词条（游客可读）。返回 `{version, tags}`；页面本地过滤与随机，不逐条请求。 */
export async function listLexiconTags() {
  const result = await requestJson('/api/lexicon/tags');
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data;
}

/** 管理员新增词条：只发 category / en / zh（id 与别名由服务端决定），返回新词条。 */
export async function createLexiconTag(payload) {
  const result = await requestJson('/api/lexicon/tags', jsonBody(payload));
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.tag;
}

/** 管理员编辑词条：payload 只含改过的 category / en / zh，返回更新后的词条。 */
export async function updateLexiconTag(id, payload) {
  const result = await requestJson(
    '/api/lexicon/tags/' + encodeURIComponent(id),
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }
  );
  if (!result.ok || !result.data) {
    throw parseError(result.status, result.data);
  }
  return result.data.tag;
}

/** 管理员软删词条（204，无响应体）；已软删 / 不存在由服务端回 404。 */
export async function deleteLexiconTag(id) {
  const result = await requestJson(
    '/api/lexicon/tags/' + encodeURIComponent(id),
    { method: 'DELETE' }
  );
  if (!result.ok) {
    throw parseError(result.status, result.data);
  }
}
