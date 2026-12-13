// 顶部导航条（#47 / #70）：五项站点导航 + 账号区。
//
// 分成两步是为了可测：`navItems` / `siteNavItems` 是纯函数（node 里直接断言），
// `renderNav` 才碰 DOM；DOM 用传入的 `doc`（默认全局 document）创建，全部 textContent，
// 不拼 innerHTML。
//
// #70 的两条约定：
// 1. 五项固定顺序：首页、文生图、画廊、用户空间、后台；画廊页还不存在，入口是占位
//    （渲染成不可点的 span + 「即将上线」提示），不做成会 404 的死链。
// 2. 「后台」这一项也先占位（提示「管理员登录后可用」）：ADR-0006 §6 规定用户页不出现
//    管理员入口，真正的「只对管理员显示」由 #76 的导航收口切换。本票只把五项列出来，
//    不提前改导航的权限语义。

/** 五项站点导航的唯一配置；页面只从这里取，不在各页另抄一份。 */
export const SITE_NAV = [
  { key: 'home', label: '首页', href: '/' },
  // 首页与文生图暂时共用 index.html，直到 #76 拆出首页壳。
  { key: 'generate', label: '文生图', href: '/index.html' },
  { key: 'gallery', label: '画廊', placeholder: '即将上线' },
  { key: 'space', label: '用户空间', href: '/space.html' },
  { key: 'admin', label: '后台', placeholder: '管理员登录后可用' }
];

/** 未读角标的文字：0 条不显示；超过 99 显示 99+（页面只负责把它放进 `span.nav-badge`）。 */
export function unreadBadge(unread) {
  const value = Math.floor(Number(unread));
  if (!Number.isFinite(value) || value <= 0) {
    return '';
  }
  return value > 99 ? '99+' : String(value);
}

/**
 * 五项站点导航项（顺序固定，与身份无关）。
 * 返回 `{kind: 'link'|'placeholder', key, label, href?, hint?}`；画廊与后台是 placeholder。
 */
export function siteNavItems() {
  return SITE_NAV.map(function (item) {
    if (item.placeholder) {
      return { kind: 'placeholder', key: item.key, label: item.label, hint: item.placeholder };
    }
    return { kind: 'link', key: item.key, label: item.label, href: item.href };
  });
}

/**
 * 返回导航项：站点五项在前，账号区在后。
 * 账号区：游客是「登录 / 注册」；登录后是昵称、（冻结提示）、登出。
 * 未读角标只挂在「用户空间」这一项上（#53）。
 */
export function navItems(user, unread) {
  const items = siteNavItems();
  const space = items.find(function (item) { return item.key === 'space'; });
  const badge = unreadBadge(unread);
  if (user && space && badge) {
    space.badge = badge;
  }
  if (!user) {
    items.push({ kind: 'button', label: '登录 / 注册', action: 'login' });
    return items;
  }
  items.push({ kind: 'text', label: '你好，' + (user.nickname || user.email) });
  // 冻结账号只能查看：导航上直接标出来，不用进用户页才发现。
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
      link.className = 'nav-link';
      link.href = item.href;
      link.textContent = item.label;
      if (item.badge) {
        // 未读数单独一个 span：结构与文案（title）在这里；角标外观由 theme.css 提供。
        const badge = documentRef.createElement('span');
        badge.className = 'nav-badge';
        badge.textContent = item.badge;
        badge.title = '未读消息 ' + item.badge + ' 条';
        link.appendChild(badge);
      }
      container.appendChild(link);
    } else if (item.kind === 'placeholder') {
      // 占位入口不可点：span 没有 href，不会导航，也就不会 404。
      const placeholder = documentRef.createElement('span');
      placeholder.className = 'nav-link nav-disabled';
      placeholder.textContent = item.label + '（' + item.hint + '）';
      placeholder.title = item.label + item.hint + '，敬请期待';
      container.appendChild(placeholder);
    } else if (item.kind === 'button') {
      const button = documentRef.createElement('button');
      button.type = 'button';
      button.className = item.action === 'login' ? 'btn btn--primary' : 'btn';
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
