// 账号相关的 HTTP 封装（#47）。页面只依赖这里，不自己拼 fetch 与错误体。
//
// 约定：后端所有业务错误都是 `{error: {code, message, detail?}}`；这里统一抛 ApiError，
// 调用方按 `err.code` 分支（例如 401 → 弹登录框），不解析文案。

/** 业务错误：`code` 是后端错误码（E_AUTH_REQUIRED / E_LOGIN_FAILED / …）。 */
export class ApiError extends Error {
  constructor(code, message, status) {
    super(message || code || '请求失败');
    this.name = 'ApiError';
    this.code = code || 'E_BAD_REQUEST';
    this.status = status;
  }
}

function parseError(status, data) {
  const error = data && data.error ? data.error : {};
  return new ApiError(error.code, error.message, status);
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