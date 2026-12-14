# 前端样式与导航（#70）

本文件是样式层与全局导航的**最小用法说明**：后面几张功能票直接照这里抄，不要再各写一份
`<style>`，也不要引入构建链或第三方 UI 框架。

## 1. 唯一来源

- 样式全部在 `static/theme.css`。每个页面只写一行：

  ```html
  <link rel="stylesheet" href="/theme.css">
  ```

- 页面里**不再出现** `<style>` 或 `style="…"`。页面只负责结构（HTML）与行为（`static/js/*.js`）。
- 现状：五个页面各有一个 HTML——首页是 `home.html`（由 FastAPI 在 `/` 返回，见 `app/main.py`），
  文生图表单是 `index.html`（#76 拆开），画廊是 `gallery.html`（#73），用户空间是 `space.html`，
  后台是 `admin.html`。新增页面时同样只 link 这一份。
- `static/theme.css` 里按顺序分四段：变量 → 基础元素 → 四类组件 → 各页面局部规则。
  新增页面把自己的局部规则放到最后一节，不要复制别页的规则。
- 基础元素与各页局部规则不是第五类组件，而是为了满足「样式来源只有一处」才放进同一文件；
  #77 若要把组件层单独拆出去，直接在这个文件里分节整理即可。

## 2. 变量

改视觉先改变量，不要在规则里写死颜色、间距、圆角或字号。

| 变量 | 用途 |
|---|---|
| `--color-text` / `--color-text-strong` / `--color-text-muted` | 正文 / 强调文字 / 次要文字 |
| `--color-ok` / `--color-danger` | 成功 / 错误与危险操作 |
| `--color-surface` / `--color-surface-soft` / `--color-surface-muted` | 面板、只读区、代码与占位底色 |
| `--color-border` / `--color-border-soft` | 控件边框 / 分隔线 |
| `--color-accent` / `--color-on-accent` | 主按钮与选中态 / 其上的文字 |
| `--color-focus` | 键盘焦点环 |
| `--space-1` … `--space-6` / `--space-page` | 间距刻度（`.25rem` → `2rem`）与页面外边距 |
| `--radius-sm` / `--radius-md` / `--radius-lg` / `--radius-pill` | 小圆角 / 控件 / 卡片 / 胶囊（角标） |
| `--font-family` / `--font-size-xs` … `--font-size-xl` / `--line-height` | 字体、字号刻度、行高 |

> #70 只做变量归一：后台表格的 `.95rem`、用户空间卡片图注的 `.8rem` 统一到
> `--font-size-sm`（`.85rem`）；`.dialog` 补了边框 / 内边距 / 遮罩。若后续要求逐像素还原，
> 把这几处改回原值即可。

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

- `.card` 只提供底色与圆角这一层语义。**边框、内边距与阴影留给 #77 的美化票**——#70 的
  约束是「只换变量、不改布局」，所以这里不改变现有容器的盒模型。
- 页面局部规则可以给**自己的**容器补盒模型（例如首页 `.home-entry` 的 `padding` / `border`）；
  `.card` 本身仍不提供这些，别把页面级样式写进组件层。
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
- 成组的字段（例如高级参数面板）用 `.field-group`（`<fieldset class="field-group">`），
  它负责边框与内边距，字段仍用原生 `label` / `input`。
- 对话框里的表单用 `.dialog .form` 的间距，不需要再写 `margin`。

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

## 4. 全局导航（`static/js/nav.js`）

五项入口的顺序固定在 `SITE_NAV` 里，所有页面共用：

| 入口 | 现状 |
|---|---|
| 首页 | `/`（`static/home.html`，入口壳） |
| 文生图 | `/index.html`（表单与结果区） |
| 画廊 | `/gallery.html`（#73 落地：我的投稿 + 资产投稿入口） |
| 用户空间 | `/space.html`（未读数角标挂在这里） |
| 后台 | `/admin.html`（**仅管理员**：#76 起按身份过滤） |

「后台」在配置里带 `adminOnly: true`，由 `navItems` 按 `user.role === 'admin'` 过滤；
普通用户与游客看到的仍是前四项。ADR-0006 §6 / `docs/api.md` 与这张表在 #76 一起改过。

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

- `navItems(user, unread)` 返回站点项（管理员五项、其余身份四项）+ 账号区
  （游客是「登录 / 注册」，登录后是昵称与「登出」）。
- 纯函数返回 `{kind, key, label, href?, badge?, action?}`；`renderNav` 只负责画 DOM，
  所以 `tests/test_static_js.py` 能在 node 里直接断言「有哪几项、后台是否出现、角标挂在哪一项」。
- 画廊与首页落地时只改 `SITE_NAV` 里对应的那一项，其余页面不用动。#76 后不再有占位项；
  导航的 `href` 必须指向真实存在的静态文件（首页 `/` 由 `home.html` 提供）。
- 后台由 #76 新增：`SITE_NAV` 加 `{ key: 'admin', label: '后台', href: '/admin.html', adminOnly: true }`，
  由 `navItems` 按管理员身份过滤。导航的 `href` 必须是真实存在的静态文件或 `/`。

## 5. 改动的边界

- 本层只做「变量 + 四类组件 + 导航」；视觉统一放 #77，且只调样式与类名，不改 DOM 契约与模块接口。
- 不引入构建链、node 依赖、第三方 UI 框架；CSS 是手写的静态文件，由 FastAPI 从 `static/` 直接挂载。
- 红线不变：页面不构造 `img.src`、不出现图片端点、不拼 `innerHTML`；这些由
  `tests/test_static_js.py` 守住。
- 新增页面或新增控件后跑一次：

  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_static_js.py
  ```

  它会检查：每个 `static/*.html` 都 link 了 `/theme.css`、没有内联 `<style>`、五项导航与画廊链接、
  JS 生成的卡片/按钮挂了组件类。
