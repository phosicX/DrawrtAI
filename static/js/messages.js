// 消息列表的纯逻辑（#53，ADR-0006 §7）：消息种类的中文名与行渲染。
//
// 与 nav.js / admin.js 同一套做法：渲染函数接收 `doc`，node 里配假 document 就能真执行。
// 页面只负责取数；这里不拼 innerHTML，正文一律 textContent（消息正文含管理员写的原因）。
//
// 消息是只读的账号通知：没有删除 / 清空按钮，也不提供这类函数。
import { formatTime } from './format.js';

/** `kind` 只有 frozen / unfrozen（库里的 CHECK）；未知值给一个中性说法，不显示 undefined。 */
export function messageKindLabel(kind) {
  if (kind === 'frozen') {
    return '账号被冻结';
  }
  if (kind === 'unfrozen') {
    return '账号已解冻';
  }
  return '账号通知';
}

/**
 * 把消息画进列表容器（`<ul>`）：每条一行「种类 · 时间」+ 正文；空列表给一句空态。
 * 顺序由服务端保证（最新在前），这里不再重排。
 */
export function renderMessageList(listEl, messages, doc) {
  const documentRef = doc || globalThis.document;
  listEl.replaceChildren();
  if (!messages || messages.length === 0) {
    const empty = documentRef.createElement('li');
    empty.className = 'muted';
    empty.textContent = '还没有消息。';
    listEl.appendChild(empty);
    return;
  }

  messages.forEach(function (message) {
    const item = documentRef.createElement('li');

    const head = documentRef.createElement('p');
    head.className = 'message-head';
    const kind = documentRef.createElement('strong');
    kind.textContent = messageKindLabel(message.kind);
    const time = documentRef.createElement('span');
    time.className = 'muted';
    time.textContent = ' · ' + formatTime(message.created_at);
    head.appendChild(kind);
    head.appendChild(time);

    const body = documentRef.createElement('p');
    body.className = 'message-body';
    body.textContent = message.body || '';

    item.appendChild(head);
    item.appendChild(body);
    listEl.appendChild(item);
  });
}
