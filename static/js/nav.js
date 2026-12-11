// 顶部导航条（#47）：游客看到「登录 / 注册」，登录后看到昵称 → 用户空间 + 登出。
//
// 分成两步是为了可测：`navItems` 是纯函数（node 里直接断言），`renderNav` 才碰 DOM；
// DOM 用传入的 `doc`（默认全局 document）创建，全部 textContent，不拼 innerHTML。

/** 未读角标的文字：0 条不显示；超过 99 显示 99+（页面只负责把它放进 `span.nav-badge`）。 */
export function unreadBadge(unread) {
  const value = Math.floor(Number(unread));
  if (!Number.isFinite(value) || value <= 0) {
    return '';
  }
  return value > 99 ? '99+' : String(value);
}

/** 返回导航项：{kind: 'text'|'link'|'button', label, href?, action?, badge?}。 */
export function navItems(user, unread) {
  if (!user) {
    return [{ kind: 'button', label: '登录 / 注册', action: 'login' }];
  }
  const space = { kind: 'link', label: '用户空间', href: '/space.html' };
  // 未读消息挂在用户空间入口上（#53）：打开用户页的消息面板就把它们标已读。
  const badge = unreadBadge(unread);
  if (badge) {
    space.badge = badge;
  }
  const items = [
    { kind: 'text', label: '你好，' + (user.nickname || user.email) },
    space
  ];
  // 管理端只认 /admin.html 一个入口（ADR-0006 §6）：导航条不挂管理链接，
  // 管理员登录时由 index.html 直接落到管理页，用户页不出现管理入口。
  if (user.status === 'frozen') {
    items.push({ kind: 'text', label: '账号已冻结（只能查看）' });
  }
  items.push({ kind: 'button', label: '登出', action: 'logout' });
  return items;
}

export function renderNav(container, options, doc) {
  const documentRef = doc || globalThis.document;
  const { user, unread, onLogin, onLogout } = options || {};
  container.replaceChildren();
  navItems(user, unread).forEach(function (item) {
    if (item.kind === 'link') {
      const link = documentRef.createElement('a');
      link.href = item.href;
      link.textContent = item.label;
      if (item.badge) {
        // 未读数单独一个 span：结构与文案（title）在这里；角标外观由各页的 #site-nav 规则提供。
        const badge = documentRef.createElement('span');
        badge.className = 'nav-badge';
        badge.textContent = item.badge;
        badge.title = '未读消息 ' + item.badge + ' 条';
        link.appendChild(badge);
      }
      container.appendChild(link);
    } else if (item.kind === 'button') {
      const button = documentRef.createElement('button');
      button.type = 'button';
      button.textContent = item.label;
      button.addEventListener('click', function () {
        if (item.action === 'login' && onLogin) {
          onLogin();
        } else if (item.action === 'logout' && onLogout) {
          onLogout();
        }
      });
      container.appendChild(button);
    } else {
      const span = documentRef.createElement('span');
      span.textContent = item.label;
      container.appendChild(span);
    }
  });
}