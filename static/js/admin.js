// 管理页的纯逻辑（#51）：冻结原因校验、能否操作、行渲染。
//
// 与 nav.js 同一套做法：纯函数 + 传 `doc` 的渲染函数，node 里配假 document 就能真执行。
// 页面只负责取数、分页与弹窗；不拼 innerHTML，所有字段一律 textContent。
//
// 红线（AGENTS §6 / ADR-0006 §6）：管理端只展示账号状态，**不展示任何图片或提示词**。

export const FREEZE_REASON_MAX_CHARS = 200;

/** 返回 '' 表示可用，否则是给管理员看的一句话；与后端 `freeze_reason_problem` 同口径。 */
export function freezeReasonProblem(reason) {
  const value = (reason || '').trim();
  if (!value) {
    return '冻结必须填写原因';
  }
  if (value.length > FREEZE_REASON_MAX_CHARS) {
    return '冻结原因最多 ' + FREEZE_REASON_MAX_CHARS + ' 个字符';
  }
  return '';
}

/** 自己不能冻结/解冻自己（后端也会拒；前端先拦住，少一次往返）。 */
export function canModerate(selfId, user) {
  if (!user || selfId === null || selfId === undefined) {
    return false;
  }
  return String(user.id) !== String(selfId);
}

export function statusLabel(user) {
  return user && user.status === 'frozen' ? '已冻结' : '正常';
}

/** 后端时间统一是 naive UTC（ADR-0006 §5）：补 Z 再按浏览器时区展示到分钟。 */
export function formatTime(value) {
  if (!value) {
    return '—';
  }
  const text = String(value);
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(text);
  const date = new Date(hasZone ? text : text + 'Z');
  if (Number.isNaN(date.getTime())) {
    return text;
  }
  const pad = function (n) { return String(n).padStart(2, '0'); };
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) +
    ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
}

function cell(doc, text) {
  const td = doc.createElement('td');
  td.textContent = text;
  return td;
}

/**
 * 把一页用户画进 `<tbody>`。`options.onFreeze / onUnfreeze` 收到整行对象，
 * 由页面决定弹窗还是直接发请求。
 */
export function renderUserRows(tbody, users, options, doc) {
  const documentRef = doc || globalThis.document;
  const { selfId, onFreeze, onUnfreeze } = options || {};
  tbody.replaceChildren();
  (users || []).forEach(function (user) {
    const row = documentRef.createElement('tr');
    row.appendChild(cell(documentRef, user.email));
    row.appendChild(cell(documentRef, user.nickname));
    row.appendChild(cell(documentRef, user.role === 'admin' ? '管理员' : '用户'));
    row.appendChild(cell(documentRef, statusLabel(user)));
    row.appendChild(cell(documentRef, user.frozen_reason || '—'));
    row.appendChild(cell(documentRef, formatTime(user.created_at)));
    row.appendChild(cell(documentRef, formatTime(user.last_login_at)));

    const actions = documentRef.createElement('td');
    if (!canModerate(selfId, user)) {
      const note = documentRef.createElement('span');
      note.textContent = '（当前账号）';
      actions.appendChild(note);
    } else {
      const button = documentRef.createElement('button');
      button.type = 'button';
      button.textContent = user.status === 'frozen' ? '解冻' : '冻结';
      button.addEventListener('click', function () {
        if (user.status === 'frozen') {
          if (onUnfreeze) {
            onUnfreeze(user);
          }
        } else if (onFreeze) {
          onFreeze(user);
        }
      });
      actions.appendChild(button);
    }
    row.appendChild(actions);
    tbody.appendChild(row);
  });
}