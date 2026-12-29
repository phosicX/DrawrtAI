# 前端样式与导航（#70 / #77）

本文件是样式层与全局导航的**最小用法说明**：后面几张功能票直接照这里抄，不要再各写一份
`<style>`，也不要引入构建链或第三方 UI 框架。

#77 已经做过一次全站视觉统一：变量、页面作用域、四类组件与状态反馈都收口在这一层；
功能票只加类名，不再各补一套边框 / 间距 / 颜色。

## 1. 唯一来源

- 样式全部在 `static/theme.css`。每个页面只写一行：

  ```html
  <link rel="stylesheet" href="/theme.css">
  ```

- 页面里**不再出现** `<style>` 或 `style="…"`。页面只负责结构（HTML）与行为（`static/js/*.js`）。
- 现状：六个页面各有一个 HTML——首页是 `home.html`（由 FastAPI 在 `/` 返回，见 `app/main.py`），
  文生图表单是 `index.html`（#76 拆开），画廊是 `gallery.html`（#73），用户空间是 `space.html`，
  词库是 `lexicon.html`（#108），后台是 `admin.html`。新增页面时同样只 link 这一份。
- `static/theme.css` 里按顺序分六段：变量 → 基础元素 → 四类组件 → 状态与提示
  → 全局导航 → 各页面局部规则。
  新增页面把自己的局部规则放到最后一节，不要复制别页的规则。
- 页面私有规则一律挂在 `<body class="page-*">` 上：现有六个作用域是 `page-home`、
  `page-generate`、`page-gallery`、`page-space`、`page-lexicon`、`page-admin`。新页面先给自己一个
  `page-*`，再写局部规则，避免选择器跨页打架。
- 页面开头那段说明文字用 `.page-lede`：统一行宽（62ch），别让一句话横跨整个版心。
- 基础元素与各页局部规则不是第五类组件，而是为了满足「样式来源只有一处」才放进同一文件。

## 2. 变量

改视觉先改变量，不要在规则里写死颜色、间距、圆角或字号。

| 变量 | 用途 |
|---|---|
| `--color-text` / `--color-text-strong` / `--color-text-muted` | 正文 / 强调文字 / 次要文字 |
| `--color-ok` / `--color-danger` | 成功 / 错误与危险操作 |
| `--color-bg` | 页面底色（暖纸色；卡片是它上面的白面） |
| `--color-surface` / `--color-surface-soft` / `--color-surface-muted` | 卡片、只读区、代码与占位底色 |
| `--color-border` / `--color-border-soft` | 控件边框 / 分隔线 |
| `--color-accent` / `--color-accent-strong` / `--color-on-accent` | 主按钮与选中态 / 它的 hover / 其上的文字 |
| `--color-danger-strong` | 危险按钮的 hover |
| `--color-focus` | 键盘焦点环 |
| `--color-scrim` | 对话框遮罩 |
| `--shadow-sm` / `--shadow-md` | 卡片 / 弹窗阴影 |
| `--space-1` … `--space-6` / `--space-page` | 间距刻度（`.25rem` → `2rem`）与页面外边距 |
| `--radius-sm` / `--radius-md` / `--radius-lg` / `--radius-pill` | 小圆角 / 控件 / 卡片 / 胶囊（角标） |
| `--control-padding-y` / `--control-padding-x` / `--control-padding-x-compact` | 按钮与输入框的内边距 |
| `--chip-padding-y` / `--chip-padding-x` / `--badge-min-width` / `--badge-padding-x` | 状态胶囊与未读角标 |
| `--nav-padding-y` / `--nav-padding-x` | 导航项与标签页 |
| `--code-padding-y` / `--code-padding-x` | 行内代码 |
| `--border-width` / `--focus-ring-width` / `--focus-ring-offset` / `--focus-ring-offset-compact` | 描边与焦点环 |
| `--font-family` / `--font-mono` / `--font-size-xs` … `--font-size-hero` / `--font-size-code` | 字体与字号刻度 |
| `--line-height` / `--line-height-tight` / `--line-height-snug` / `--line-height-code` | 正文 / 标题 / 图注 / 代码的行高 |
| `--page-max` / `--page-max-wide` | 版心（后台更宽） |

#77 定了对比度底线：正文、次要文字、状态色、主按钮上的文字都必须过 WCAG AA（4.5:1），
`tests/test_static_js.py` 直接按变量算对比度，不靠肉眼。规则里不写死颜色 / 间距 / 圆角 /
字号——要换主题只改 `:root`。

## 3. 四类组件

### 按钮 `.btn`

```html
<button type="button" class="btn">次要操作</button>
<button type="submit" class="btn btn--primary">主操作</button>
<button type="button" class="btn btn--danger">删除 / 冻结</button>
```

- 主操作（`btn--primary`）按**每个表单**只给一个；同一个对话框里有多个表单（登录 / 注册）
  时各自一个。危险操作一律 `btn--danger`。
- 禁用用原生 `disabled`，样式已包含；不要自己写 `opacity`。
- JS 生成按钮时也要 `className = 'btn'`（例如 `gallery.js`、`detail.js`、`admin.js`、`nav.js`）。

### 卡片 `.card`

```html
<section class="card">…</section>
<figure class="card gallery-card">…</figure>
```

- `.card` 提供底色、圆角、边框、内边距与轻阴影（#77 补齐 #70 留白的那一层）。页面**不再**
  给自己的容器补边框 / 内边距；需要更紧的卡片（例如结果区 `.result-card`）只覆盖 `padding`。
- 卡片里的动作按钮自动换行：`.gallery-card` 是 `flex-wrap` 容器，图 / 说明各占整行，
  按钮按 `flex: 0 0 auto` 排成几行。新卡片沿用 `.gallery-card`，不要另写网格。
- 历史 / 收藏的卡片同时在 `gallery.js` 里带 `gallery-card`，作品墙（#73 起）沿用 `.gallery` 网格；
  画廊页的投稿卡与资产卡还分别带 `submission-card` / `asset-card`，局部规则同在 `theme.css` 最后一节。

### 表单 `.form`

```html
<form class="form">
  <label for="name">昵称</label>
  <input id="name" type="text">
  <button type="submit" class="btn btn--primary">保存</button>
</form>
```

- `.form` 是「一行字段 + 按钮」的横排布局；输入框的边框、内边距与字号自动继承。
- 需要更宽的输入行时加 `form--wide`（文生图页的提示词就是这一档）。
- 需要整列排布的长表单用 `.form--stack`（投稿 / 词条对话框）；它只在 `.form` 上改成
  一列字段与按钮，页面不要再另写 `flex-direction: column`。
- 成组的字段（例如高级参数面板）用 `.field-group`（`<fieldset class="field-group">`），
  它负责边框与内边距，字段仍用原生 `label` / `input`。
- 对话框里的表单用 `.dialog .form` 的间距，不需要再写 `margin`。
- 禁用态一律用原生 `disabled`：按钮与输入控件各有统一视觉，不要自己写 `opacity` / 颜色。

### 对话框 `.dialog`

```html
<dialog id="detail-dialog" class="dialog">
  …
  <div class="dialog-actions">
    <button type="button" class="btn">关闭</button>
  </div>
</dialog>
```

- 普通宽度的弹窗直接用 `.dialog`；冻结原因这类窄表单加 `dialog--compact`。
- 按钮组用 `.dialog-actions`（横排、自动换行），不要各写一套 `display:flex`；
  详情弹窗沿用原有的 `.detail-actions`，两者共用同一条规则。
- 弹窗内容一律 `createElement` / `textContent` 构造，不拼 `innerHTML`。

## 4. 状态与提示

空态、加载态、成功与错误只有一套语气，别为某一页另起名字：

| 类 / 属性 | 用途 |
|---|---|
| `.muted` | 加载中、空态、次要说明 |
| `.ok` / `.bad` | 成功 / 错误与危险提示 |
| `.status` + `.status--pending|approved|rejected|withdrawn|offline` | 投稿状态胶囊 |
| `role="status"` / `role="alert"` | 会被 JS 回写的状态行 / 错误行（失败时切到 alert） |

- 页面上每个会被回写的提示位都带 `role="status"` 或 `role="alert"`：静态页面写在 HTML 里，
  弹窗里由 `detail.js` / `work-detail.js` 建 `p` 时设置；读屏能播报，样式也只在
  `[role="status"]` / `[role="alert"]` 上收口（字号、间距、空行折叠）。
- 语气按结果选，不按位置选：进行中 / 空态 / 提示走 `.muted`，动作成功走 `.ok`，
  失败与不可用一律 `.bad`（同一个提示位失败时把 `role` 切到 `alert`，恢复后切回 `status`）；
  不要让某个容器里的提示「天然是红的」。
- 空字符串的状态行自动 `display: none`，不留一条空白间距。
- 键盘焦点统一 `:focus-visible`（按钮 / 链接 / 输入 / 标签页），不要 `outline: none`
  或只给 hover 样式。

## 5. 全局导航（`static/js/nav.js`）

六项入口的顺序固定在 `SITE_NAV` 里，所有页面共用：

| 入口 | 现状 |
|---|---|
| 首页 | `/`（`static/home.html`，入口壳） |
| 文生图 | `/index.html`（表单与结果区） |
| 画廊 | `/gallery.html`（#73 落地：我的投稿 + 资产投稿入口） |
| 用户空间 | `/space.html`（未读数角标挂在这里） |
| 词库 | `/lexicon.html`（#108 落地：本地过滤 / 正负池 / 导入文生图；游客只读） |
| 后台 | `/admin.html`（**仅管理员**：#76 起按身份过滤） |

「后台」在配置里带 `adminOnly: true`，由 `navItems` 按 `user.role === 'admin'` 过滤；
普通用户与游客看到的是前五项（含词库）。ADR-0006 §6 / `docs/api.md` 与这张表在 #76 一起改过，
#108 新增词库一项。

用法：

```js
import { navItems, renderNav } from '/js/nav.js';

renderNav(document.getElementById('site-nav'), {
  user: account,          // null = 游客
  unread: unread,         // 0 不显示角标；>99 显示 99+
  onLogin: openAuth,
  onLogout: doLogout
});
```

- `navItems(user, unread)` 返回站点项（管理员六项、其余身份五项）+ 账号区
  （游客是「登录 / 注册」，登录后是昵称与「登出」）。
- 纯函数返回 `{kind, key, label, href?, badge?, action?}`；`renderNav` 只负责画 DOM，
  所以 `tests/test_static_js.py` 能在 node 里直接断言「有哪几项、后台是否出现、角标挂在哪一项」。
- 画廊与首页落地时只改 `SITE_NAV` 里对应的那一项，其余页面不用动。#76 后不再有占位项；
  导航的 `href` 必须指向真实存在的静态文件（首页 `/` 由 `home.html` 提供）。
- 后台由 #76 新增：`SITE_NAV` 加 `{ key: 'admin', label: '后台', href: '/admin.html', adminOnly: true }`，
  由 `navItems` 按管理员身份过滤。导航的 `href` 必须是真实存在的静态文件或 `/`。

## 6. 改动的边界

- 本层只做「变量 + 四类组件 + 状态语气 + 导航」；#77 的视觉统一只调样式与类名，
  不改 DOM 契约与模块接口。
- 不引入构建链、node 依赖、第三方 UI 框架；CSS 是手写的静态文件，由 FastAPI 从 `static/` 直接挂载。
- 红线不变：页面不构造 `img.src`、不出现图片端点、不拼 `innerHTML`；这些由
  `tests/test_static_js.py` 守住。
- 新增页面或新增控件后跑一次：

  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_static_js.py
  ```

  它会检查：每个 `static/*.html` 都 link 了 `/theme.css`、没有内联 `<style>` / `style="…"`、
  六项导航与画廊链接、JS 生成的卡片/按钮挂了组件类；#77 起还会检查页面作用域类、
  状态行的 `role`、对比度（AA）、焦点可见性、禁用态与 `.card` 的盒模型。
