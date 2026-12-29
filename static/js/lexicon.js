// 词库页面（#108）：本地过滤 / 随机选词 / 正负池 / 导入文生图。
//
// 与其它可测模块同一套做法：纯函数放在这里，页面只负责取数与 DOM 接线。
// 分类白名单与顺序来自 app/models/lexicon.py 的 LexiconCategory；页面不自己发明分类。
// 词条的中文别名只参与本地检索，不作为可选词条展示（ADR-0009 决定 8 / 14）。

export const ALL_CATEGORY = 'all';

/** 19 个白名单分类与中文展示名；顺序即分类标签页顺序（与后端白名单一致）。 */
export const LEXICON_CATEGORIES = [
  { id: 'style', label: '画风' },
  { id: 'artist', label: '画家' },
  { id: 'composition', label: '构图' },
  { id: 'camera', label: '镜头' },
  { id: 'lighting', label: '光影' },
  { id: 'base', label: '基础' },
  { id: 'body', label: '身体' },
  { id: 'pose', label: '姿势' },
  { id: 'expression', label: '表情' },
  { id: 'hair', label: '发型' },
  { id: 'face', label: '面部' },
  { id: 'clothing', label: '服饰' },
  { id: 'accessory', label: '配饰' },
  { id: 'environment', label: '环境' },
  { id: 'weather', label: '天气' },
  { id: 'props', label: '道具' },
  { id: 'negative', label: '负向' },
  { id: 'extra', label: '补充' },
  { id: 'text', label: '长句' }
];

/** 分类 id → 中文展示名；未知分类退回 id 本身。 */
export function categoryLabel(category) {
  const found = LEXICON_CATEGORIES.find(function (item) { return item.id === category; });
  return found ? found.label : String(category || '');
}

/** 词条默认所属池：negative 分类默认负向，其余 18 类默认正向（ADR-0009 决定 15）。 */
export function defaultPool(tag) {
  return tag && tag.category === 'negative' ? 'negative' : 'positive';
}

function normalizeText(value) {
  return String(value === undefined || value === null ? '' : value).trim();
}

/**
 * 本地过滤：分类精确匹配（'' / 'all' = 全部），关键词对 en / zh / 中文别名做大小写不敏感子串匹配。
 * 空关键词不改变结果；请求的标签缺失时按空串处理，不让整页渲染崩掉。
 */
export function filterLexiconTags(tags, options) {
  const opts = options || {};
  const category = normalizeText(opts.category);
  const needle = normalizeText(opts.query).toLowerCase();
  const wantCategory = category && category !== ALL_CATEGORY ? category : '';
  const list = Array.isArray(tags) ? tags : [];
  return list.filter(function (tag) {
    if (!tag) {
      return false;
    }
    if (wantCategory && tag.category !== wantCategory) {
      return false;
    }
    if (!needle) {
      return true;
    }
    const aliases = Array.isArray(tag.aliases_zh) ? tag.aliases_zh : [];
    const haystack = [tag.en, tag.zh].concat(aliases)
      .filter(function (value) { return typeof value === 'string'; })
      .join('\n')
      .toLowerCase();
    return haystack.indexOf(needle) !== -1;
  });
}

/**
 * 随机选词：按默认池（正向 = 非 negative 分类；负向 = negative 分类）不放回抽取 count 条。
 * `category` 可进一步限定分类；`random` 可注入（测试用 0..1 的伪随机函数）。
 */
export function randomLexiconTags(tags, options) {
  const opts = options || {};
  const wanted = opts.count === undefined ? 3 : opts.count;
  const count = Math.max(0, Math.floor(Number(wanted)));
  if (!Number.isFinite(count) || count === 0) {
    return [];
  }
  const polarity = opts.polarity === 'negative' ? 'negative' : 'positive';
  const category = normalizeText(opts.category);
  const wantCategory = category && category !== ALL_CATEGORY ? category : '';
  const random = typeof opts.random === 'function' ? opts.random : Math.random;
  const pool = (Array.isArray(tags) ? tags : []).filter(function (tag) {
    if (!tag) {
      return false;
    }
    if (defaultPool(tag) !== polarity) {
      return false;
    }
    return !wantCategory || tag.category === wantCategory;
  });
  const shuffled = pool.slice();
  const limit = Math.min(count, shuffled.length);
  for (let i = 0; i < limit; i += 1) {
    let r = Number(random());
    if (!Number.isFinite(r)) {
      r = 0;
    }
    r = Math.min(Math.max(r, 0), 0.999999999);
    const pick = i + Math.floor(r * (shuffled.length - i));
    const held = shuffled[i];
    shuffled[i] = shuffled[pick];
    shuffled[pick] = held;
  }
  return shuffled.slice(0, limit);
}

/** 空的选择状态：正向 / 负向各一份 id 列表（数据层不存极性，只在页面状态里）。 */
export function emptySelection() {
  return { positive: [], negative: [] };
}

function copySelection(selection) {
  return {
    positive: Array.isArray(selection && selection.positive) ? selection.positive.slice() : [],
    negative: Array.isArray(selection && selection.negative) ? selection.negative.slice() : []
  };
}

/** 把任意词条放入指定池（已经在另一侧的会被移到这一侧；同一侧不重复）。返回新状态。 */
export function addToSelection(selection, tagId, pool) {
  const next = copySelection(selection);
  const target = pool === 'negative' ? 'negative' : 'positive';
  const other = target === 'positive' ? 'negative' : 'positive';
  next[other] = next[other].filter(function (id) { return id !== tagId; });
  if (next[target].indexOf(tagId) === -1) {
    next[target].push(tagId);
  }
  return next;
}

/**
 * 用一批随机词条替换指定池；同一批 id 会从另一侧移除，保持「一个词条只在一侧」的约束。
 */
export function replacePoolSelection(selection, pool, ids) {
  const next = copySelection(selection);
  const target = pool === 'negative' ? 'negative' : 'positive';
  const other = target === 'positive' ? 'negative' : 'positive';
  const picked = (Array.isArray(ids) ? ids : []).slice();
  const pickedSet = new Set(picked);
  next[target] = picked;
  next[other] = next[other].filter(function (id) { return !pickedSet.has(id); });
  return next;
}

/** 从指定池移除一个词条；返回新状态。 */
export function removeFromSelection(selection, tagId, pool) {
  const next = copySelection(selection);
  const target = pool === 'negative' ? 'negative' : 'positive';
  next[target] = next[target].filter(function (id) { return id !== tagId; });
  return next;
}

/** 词条被管理员软删 / 重新拉取后，清理已选中的失效 id。 */
export function pruneSelection(selection, tags) {
  const alive = new Set((Array.isArray(tags) ? tags : []).map(function (tag) { return tag.id; }));
  const next = copySelection(selection);
  return {
    positive: next.positive.filter(function (id) { return alive.has(id); }),
    negative: next.negative.filter(function (id) { return alive.has(id); })
  };
}

// ---- 导入文生图（#108）：只存英文词，页面间通过 sessionStorage 交接 ----

/** sessionStorage 的键：只在本页点击「导入文生图」时写入，文生图页读取后立即移除。 */
export const LEXICON_IMPORT_KEY = 'drawrtai.lexicon.import';

function cleanWords(words) {
  const seen = new Set();
  const out = [];
  (Array.isArray(words) ? words : []).forEach(function (word) {
    const text = normalizeText(word);
    if (!text) {
      return;
    }
    const key = text.toLowerCase();
    if (seen.has(key)) {
      return;
    }
    seen.add(key);
    out.push(text);
  });
  return out;
}

/**
 * 已选英文词 → 导入计划：有负向词 = 高级模式，正 / 负分别填；没有负向词 = 普通模式，
 * 正向词用 `, ` 拼成描述。href 带 ?mode= 只是给页面一个可读的落点（ADR-0009 决定 16）。
 */
export function lexiconImportPlan(positiveWords, negativeWords) {
  const positive = cleanWords(positiveWords);
  const negative = cleanWords(negativeWords);
  const mode = negative.length > 0 ? 'advanced' : 'normal';
  return {
    mode: mode,
    positive: positive,
    negative: negative,
    prompt: positive.join(', '),
    negativePrompt: negative.join(', '),
    href: '/index.html?mode=' + mode
  };
}

/**
 * 导入前的业务约束：正向提示词必填，所以只选负向词不能单独导入。
 * 返回 '' 表示可导入，否则是一句给用户看的中文提示。
 */
export function lexiconImportProblem(positiveWords, negativeWords) {
  const positive = cleanWords(positiveWords);
  const negative = cleanWords(negativeWords);
  if (positive.length > 0) {
    return '';
  }
  if (negative.length > 0) {
    return '负向词条不能单独导入：请先至少选择一个正向词条（正向提示词必填）。';
  }
  return '请先选择至少一个词条。';
}

/** 写 sessionStorage（只写英文词 + mode）；空词表或只选负向词返回 null，不写无效载荷。 */
export function writeLexiconImport(storage, positiveWords, negativeWords) {
  if (lexiconImportProblem(positiveWords, negativeWords)) {
    return null;
  }
  const plan = lexiconImportPlan(positiveWords, negativeWords);
  storage.setItem(LEXICON_IMPORT_KEY, JSON.stringify({
    mode: plan.mode,
    positive: plan.positive,
    negative: plan.negative
  }));
  return plan;
}

/** 读取并消费 sessionStorage 里的导入计划；没有 / 坏 JSON / 空词表一律返回 null。 */
export function readLexiconImport(storage) {
  if (!storage) {
    return null;
  }
  let raw = null;
  try {
    raw = storage.getItem(LEXICON_IMPORT_KEY);
  } catch (err) {
    return null;
  }
  if (!raw) {
    return null;
  }
  try {
    storage.removeItem(LEXICON_IMPORT_KEY);
  } catch (err) {
    // 读一次即消费；存储不可写时仍然让本次回填继续（刷新最多再回填一次）。
  }
  let data = null;
  try {
    data = JSON.parse(raw);
  } catch (err) {
    return null;
  }
  if (!data || typeof data !== 'object') {
    return null;
  }
  const plan = lexiconImportPlan(data.positive, data.negative);
  if (lexiconImportProblem(plan.positive, plan.negative)) {
    return null;
  }
  return plan;
}

/**
 * 文生图页只应改这三个表单字段（mode / prompt / negativePrompt）；模型、分辨率、
 * 计数与采样参数不在补丁里。返回补丁便于测试与调用方核对。
 */
export function lexiconFormPatch(imported) {
  const plan = imported || {};
  return {
    mode: plan.mode === 'advanced' ? 'advanced' : 'normal',
    prompt: typeof plan.prompt === 'string' ? plan.prompt : '',
    negativePrompt: typeof plan.negativePrompt === 'string' ? plan.negativePrompt : ''
  };
}

/** 把导入补丁写进 page controls（真正的控件由文生图页传入；这里不碰 document）。 */
export function applyLexiconImportToForm(imported, controls) {
  const patch = lexiconFormPatch(imported);
  controls.modeEl.value = patch.mode;
  controls.promptEl.value = patch.prompt;
  controls.negativeEl.value = patch.negativePrompt;
  if (typeof controls.syncMode === 'function') {
    controls.syncMode();
  }
  return patch;
}

// ---- 管理员表单（#108）：只做前端的一层提示，服务端仍会按同一口径校验 ----

export const LEXICON_TEXT_MAX_CHARS = 200;

/** 新增 / 编辑表单的本地校验；返回 '' 表示可提交，否则是一句可展示的中文提示。 */
export function lexiconTagProblem(values) {
  const form = values || {};
  const category = normalizeText(form.category);
  const known = LEXICON_CATEGORIES.some(function (item) { return item.id === category; });
  if (!known) {
    return '请选择分类';
  }
  const en = normalizeText(form.en);
  if (!en) {
    return '请填写英文写法';
  }
  if (en.length > LEXICON_TEXT_MAX_CHARS) {
    return '英文写法最多 ' + LEXICON_TEXT_MAX_CHARS + ' 个字符';
  }
  const zh = normalizeText(form.zh);
  if (!zh) {
    return '请填写中文释义';
  }
  if (zh.length > LEXICON_TEXT_MAX_CHARS) {
    return '中文释义最多 ' + LEXICON_TEXT_MAX_CHARS + ' 个字符';
  }
  return '';
}

/** 新增请求体：只含 category / en / zh；id 与 aliases_zh 由服务端决定，客户端不能传。 */
export function lexiconCreatePayload(values) {
  const problem = lexiconTagProblem(values);
  if (problem) {
    return { error: problem };
  }
  return {
    payload: {
      category: values.category,
      en: normalizeText(values.en),
      zh: normalizeText(values.zh)
    }
  };
}

/** 编辑请求体：只发相对 original 改过的字段；全没变时给一句提示，不发空 PATCH。 */
export function lexiconPatchPayload(values, original) {
  const problem = lexiconTagProblem(values);
  if (problem) {
    return { error: problem };
  }
  const before = original || {};
  const payload = {};
  if (values.category !== before.category) {
    payload.category = values.category;
  }
  if (normalizeText(values.en) !== normalizeText(before.en)) {
    payload.en = normalizeText(values.en);
  }
  if (normalizeText(values.zh) !== normalizeText(before.zh)) {
    payload.zh = normalizeText(values.zh);
  }
  if (Object.keys(payload).length === 0) {
    return { error: '没有需要保存的修改' };
  }
  return { payload: payload };
}

// ---- DOM 渲染（#108）：只用 createElement / textContent，测试可注入假 document ----

/** 分类标签页：全部 + 19 个白名单分类；选中项 `aria-selected=true`。 */
export function renderLexiconCategories(container, activeCategory, onChoose, doc) {
  const documentRef = doc || globalThis.document;
  container.replaceChildren();
  const entries = [{ id: ALL_CATEGORY, label: '全部' }].concat(LEXICON_CATEGORIES);
  entries.forEach(function (entry) {
    const button = documentRef.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.setAttribute('role', 'tab');
    button.setAttribute('aria-selected', entry.id === activeCategory ? 'true' : 'false');
    button.textContent = entry.label;
    button.addEventListener('click', function () {
      if (typeof onChoose === 'function') {
        onChoose(entry.id);
      }
    });
    container.appendChild(button);
  });
}

/**
 * 词条列表。每张卡片有「正向 / 负向」两个选择按钮（所有角色可用），管理员才多出
 * 「编辑 / 删除」；`bilingual=false` 时只渲染英文（中文释义节点根本不建）。
 */
export function renderLexiconTagList(container, tags, options, doc) {
  const documentRef = doc || globalThis.document;
  const opts = options || {};
  const bilingual = opts.bilingual !== false;
  const selection = copySelection(opts.selection);
  const positive = new Set(selection.positive);
  const negative = new Set(selection.negative);
  const canManage = opts.canManage === true;

  container.replaceChildren();
  (Array.isArray(tags) ? tags : []).forEach(function (tag) {
    if (!tag) {
      return;
    }
    const item = documentRef.createElement('article');
    item.className = 'card gallery-card lexicon-tag';

    const text = documentRef.createElement('div');
    text.className = 'lexicon-tag-text';
    const en = documentRef.createElement('span');
    en.className = 'lexicon-tag-en';
    en.textContent = tag.en || '';
    text.appendChild(en);
    if (bilingual) {
      const zh = documentRef.createElement('span');
      zh.className = 'lexicon-tag-zh muted';
      zh.textContent = tag.zh || '';
      text.appendChild(zh);
    }
    const category = documentRef.createElement('span');
    category.className = 'lexicon-tag-category muted';
    category.textContent = categoryLabel(tag.category);
    text.appendChild(category);

    const actions = documentRef.createElement('div');
    actions.className = 'lexicon-tag-actions';
    [
      { pool: 'positive', label: '正向', chosen: positive.has(tag.id) },
      { pool: 'negative', label: '负向', chosen: negative.has(tag.id) }
    ].forEach(function (entry) {
      const button = documentRef.createElement('button');
      button.type = 'button';
      button.className = 'btn';
      button.textContent = entry.label;
      button.setAttribute('aria-pressed', entry.chosen ? 'true' : 'false');
      button.title = '把「' + (tag.en || '') + '」放入' + entry.label;
      button.addEventListener('click', function () {
        if (typeof opts.onSelect === 'function') {
          opts.onSelect(tag.id, entry.pool);
        }
      });
      actions.appendChild(button);
    });

    if (canManage) {
      const edit = documentRef.createElement('button');
      edit.type = 'button';
      edit.className = 'btn';
      edit.textContent = '编辑';
      edit.addEventListener('click', function () {
        if (typeof opts.onEdit === 'function') {
          opts.onEdit(tag);
        }
      });
      actions.appendChild(edit);

      const remove = documentRef.createElement('button');
      remove.type = 'button';
      remove.className = 'btn btn--danger';
      remove.textContent = '删除';
      remove.addEventListener('click', function () {
        if (typeof opts.onDelete === 'function') {
          opts.onDelete(tag);
        }
      });
      actions.appendChild(remove);
    }

    item.appendChild(text);
    item.appendChild(actions);
    container.appendChild(item);
  });
}

/** 侧边预览：按已选 id 顺序列出；每项一行「英文（+中文） + 移除」。 */
export function renderLexiconSelection(container, ids, tags, options, doc) {
  const documentRef = doc || globalThis.document;
  const opts = options || {};
  const bilingual = opts.bilingual !== false;
  const pool = opts.pool === 'negative' ? 'negative' : 'positive';
  const byId = new Map();
  (Array.isArray(tags) ? tags : []).forEach(function (tag) {
    if (tag) {
      byId.set(tag.id, tag);
    }
  });
  const list = Array.isArray(ids) ? ids : [];
  container.replaceChildren();
  if (list.length === 0) {
    const empty = documentRef.createElement('li');
    empty.className = 'lexicon-selected-empty muted';
    empty.textContent = '未选择';
    container.appendChild(empty);
    return;
  }
  list.forEach(function (id) {
    const tag = byId.get(id);
    if (!tag) {
      return;
    }
    const item = documentRef.createElement('li');
    const text = documentRef.createElement('span');
    text.className = 'lexicon-selected-text';
    const en = documentRef.createElement('span');
    en.className = 'lexicon-selected-en';
    en.textContent = tag.en || '';
    text.appendChild(en);
    if (bilingual) {
      const zh = documentRef.createElement('span');
      zh.className = 'lexicon-selected-zh muted';
      zh.textContent = tag.zh || '';
      text.appendChild(zh);
    }
    item.appendChild(text);
    const remove = documentRef.createElement('button');
    remove.type = 'button';
    remove.className = 'btn';
    remove.textContent = '移除';
    remove.setAttribute('aria-label', '移除 ' + (tag.en || ''));
    remove.addEventListener('click', function () {
      if (typeof opts.onRemove === 'function') {
        opts.onRemove(id, pool);
      }
    });
    item.appendChild(remove);
    container.appendChild(item);
  });
}
