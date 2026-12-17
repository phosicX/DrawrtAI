// 账号表单：本地校验 + 登录/注册面板（#47）。
//
// 校验与后端同一口径（docs/api.md §3.9）：邮箱 1–254 字符且域名带点；密码 8–64 字符
// 且 UTF-8 ≤ 72 字节（bcrypt 的上限）；昵称 1–50 字符。本地只拦"确定不对"的，
// 真正的裁判仍然是后端——所以这里不做正则式的邮箱合法性判断。

import { login, register } from './api.js';

export const EMAIL_MAX_CHARS = 254;
export const PASSWORD_MIN_CHARS = 8;
export const PASSWORD_MAX_CHARS = 64;
export const PASSWORD_MAX_BYTES = 72;
export const NICKNAME_MAX_CHARS = 50;

//: 注销账号的确认词：与后端同口径（去首尾空白后**严格相等**，`app/services/accounts.py`）。
export const DELETE_CONFIRMATION = '删除';

function utf8Length(text) {
  if (typeof TextEncoder === 'function') {
    return new TextEncoder().encode(text).length;
  }
  return unescape(encodeURIComponent(text)).length;
}

/** 返回 '' 表示可用，否则是给用户看的一句话。 */
export function emailProblem(email) {
  const value = (email || '').trim();
  if (!value) {
    return '请填邮箱';
  }
  if (value.length > EMAIL_MAX_CHARS) {
    return '邮箱太长（最多 ' + EMAIL_MAX_CHARS + ' 个字符）';
  }
  const at = value.indexOf('@');
  if (at <= 0 || at === value.length - 1 || value.indexOf('@', at + 1) !== -1) {
    return '邮箱格式不对';
  }
  const domain = value.slice(at + 1);
  if (domain.indexOf('.') === -1 || domain.startsWith('.') || domain.endsWith('.')) {
    return '邮箱格式不对';
  }
  return '';
}

export function passwordProblem(password) {
  const value = password || '';
  if (value.length < PASSWORD_MIN_CHARS) {
    return '密码至少 ' + PASSWORD_MIN_CHARS + ' 个字符';
  }
  if (value.length > PASSWORD_MAX_CHARS) {
    return '密码最多 ' + PASSWORD_MAX_CHARS + ' 个字符';
  }
  if (utf8Length(value) > PASSWORD_MAX_BYTES) {
    return '密码太长（UTF-8 最多 ' + PASSWORD_MAX_BYTES + ' 字节，中文等多字节字符占得更多）';
  }
  return '';
}

export function nicknameProblem(nickname) {
  const value = (nickname || '').trim();
  if (!value) {
    return '昵称不能为空';
  }
  if (value.length > NICKNAME_MAX_CHARS) {
    return '昵称最多 ' + NICKNAME_MAX_CHARS + ' 个字符';
  }
  return '';
}

/**
 * 注销账号的确认词校验（#96）：与后端同一口径——去掉首尾空白后必须**严格等于**「删除」。
 *
 * 这里只是先拦一次，真正的裁判仍是后端（`400 E_BAD_REQUEST`）；空值与写错的提示分开，
 * 让用户知道是自己没写，而不是密码或网络出了问题。
 */
export function deleteConfirmationProblem(confirmation) {
  const value = (confirmation || '').trim();
  if (!value) {
    return '请输入确认词「' + DELETE_CONFIRMATION + '」';
  }
  if (value !== DELETE_CONFIRMATION) {
    return '确认词必须是「' + DELETE_CONFIRMATION + '」';
  }
  return '';
}

/**
 * 登录后该去哪个页面：管理员进管理页（#51），普通用户留在当前页（返回 null）。
 *
 * 放在这里而不是文生图页内联，是为了让 node 测试能直接断言这条分流。
 */
export function landingPath(user) {
  return user && user.role === 'admin' ? '/admin.html' : null;
}

/**
 * 把页面里的 `<dialog id="auth-dialog">` 接上：登录/注册两个表单、错误行、取消按钮。
 *
 * 面板只管"弹出来、验一次、成功回调"；提交被拦下后怎么重放，由调用方在
 * `onLoggedIn` 里决定（文生图页会重放刚才那次生成提交）。
 */
export function mountAuthPanel({ dialog, onLoggedIn, onCancel }) {
  const errorEl = document.getElementById('auth-error');
  const loginForm = document.getElementById('login-form');
  const registerForm = document.getElementById('register-form');
  const loginEmail = document.getElementById('login-email');
  const loginPassword = document.getElementById('login-password');
  const registerEmail = document.getElementById('register-email');
  const registerPassword = document.getElementById('register-password');
  const registerNickname = document.getElementById('register-nickname');
  const cancelEl = document.getElementById('auth-cancel');

  function showError(text) {
    errorEl.textContent = text;
  }

  function open() {
    showError('');
    if (!dialog.open) {
      dialog.showModal();
    }
  }

  function finish(user) {
    dialog.close();
    onLoggedIn(user);
  }

  cancelEl.addEventListener('click', function () {
    dialog.close();
    if (onCancel) {
      onCancel();
    }
  });

  loginForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    showError('');
    const problem = emailProblem(loginEmail.value);
    if (problem) {
      showError(problem);
      return;
    }
    try {
      finish(await login(loginEmail.value.trim(), loginPassword.value));
    } catch (err) {
      showError(err.message || ('登录失败：' + err));
    }
  });

  registerForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    showError('');
    const problem =
      emailProblem(registerEmail.value) || passwordProblem(registerPassword.value);
    if (problem) {
      showError(problem);
      return;
    }
    try {
      const nickname = registerNickname.value.trim();
      finish(await register(registerEmail.value.trim(), registerPassword.value, nickname || null));
    } catch (err) {
      showError(err.message || ('注册失败：' + err));
    }
  });

  return { open };
}
