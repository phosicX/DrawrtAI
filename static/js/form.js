// 高级模式表单的可测核心（#5）。
//
// 这里只做两件事：把表单值收敛成一份只含合法字段的提交体，以及把"非法输入"变成
// 能直接展示的中文文案。DOM 读写留在 index.html，测试用 node 直接跑这个模块——
// 所以不要在这里碰 document / window。

export const MODE_NORMAL = 'normal';
export const MODE_ADVANCED = 'advanced';

const MAX_SEED = 4294967295; // 与后端契约一致：2^32−1，不越过 JS 安全整数。
const MIN_SIDE = 64;
const MAX_SIDE = 1536;
const SIDE_GRID = 8;

function asText(value) {
  if (value === undefined || value === null) {
    return '';
  }
  return String(value).trim();
}

/** `"1024x1024"` → `{width, height}`；不是该形状时返回 null。 */
function parseResolution(value) {
  const match = /^(\d+)x(\d+)$/.exec(asText(value));
  if (!match) {
    return null;
  }
  return { width: Number(match[1]), height: Number(match[2]) };
}

/** 自定义分辨率的一条边：整数、64–1536、8 的倍数（与后端规则同源）。 */
function parseDimension(value) {
  const text = asText(value);
  if (!text) {
    return { error: '请填写自定义分辨率的宽和高' };
  }
  if (!/^-?\d+$/.test(text)) {
    return { error: '分辨率必须是整数' };
  }
  const side = Number(text);
  if (!Number.isInteger(side) || side < MIN_SIDE || side > MAX_SIDE) {
    return { error: '分辨率边长必须在 64–1536 之间' };
  }
  if (side % SIDE_GRID !== 0) {
    return { error: '分辨率边长必须是 8 的倍数' };
  }
  return { value: side };
}

function parseOptionalNumber(raw, options) {
  const text = asText(raw);
  if (!text) {
    return {};
  }
  if (!/^-?\d+(\.\d+)?$/.test(text)) {
    return { error: options.label + '必须是数字' };
  }
  const value = Number(text);
  if (!Number.isFinite(value)) {
    return { error: options.label + '必须是数字' };
  }
  if (options.integer && !Number.isInteger(value)) {
    return { error: options.label + '必须是整数' };
  }
  const belowMin = options.exclusiveMin ? value <= options.min : value < options.min;
  if (belowMin) {
    return { error: options.label + (options.exclusiveMin ? '必须大于 ' : '不能小于 ') + options.min };
  }
  if (value > options.max) {
    return { error: options.label + '不能大于 ' + options.max };
  }
  return { value: value };
}

function parseSeed(raw) {
  const text = asText(raw);
  if (!text) {
    return {};
  }
  if (!/^\d+$/.test(text)) {
    return { error: '种子必须是非负整数' };
  }
  const value = Number(text);
  if (value > MAX_SEED) {
    return { error: '种子不能超过 ' + MAX_SEED };
  }
  return { value: value };
}

/** 图数：留空按 1；只接受 1–4 的整数（与后端 `count` 契约一致）。 */
function parseCount(raw) {
  const text = asText(raw);
  if (!text) {
    return { value: 1 };
  }
  if (!/^\d+$/.test(text)) {
    return { error: '图数必须是 1–4 的整数' };
  }
  const value = Number(text);
  if (value < 1 || value > 4) {
    return { error: '图数必须是 1–4 的整数' };
  }
  return { value: value };
}

/**
 * 表单值 → POST /api/generate 的提交体。
 *
 * 返回 `{payload}` 或 `{error}`；空白的可选字段直接省略，交给后端用清单默认值。
 * 普通模式只带 mode/prompt/model/count/宽高/负向词——采样字段在普通模式会被后端拒绝。
 */
export function buildGeneratePayload(values) {
  const form = values || {};
  const mode = form.mode === MODE_ADVANCED ? MODE_ADVANCED : MODE_NORMAL;
  const prompt = asText(form.prompt);
  if (!prompt) {
    return { error: '请先填写提示词' };
  }

  const payload = { mode: mode, prompt: prompt };
  const model = asText(form.model);
  if (model) {
    payload.model = model;
  }

  // 一次请求一个任务，图数交给后端一次 batch 出完（#9）；留空按 1 张。
  const count = parseCount(form.count);
  if (count.error) {
    return { error: count.error };
  }
  payload.count = count.value;

  let width;
  let height;
  if (mode === MODE_ADVANCED && form.customSize) {
    const customWidth = parseDimension(form.customWidth);
    const customHeight = parseDimension(form.customHeight);
    if (customWidth.error || customHeight.error) {
      return { error: '自定义分辨率：' + (customWidth.error || customHeight.error) };
    }
    width = customWidth.value;
    height = customHeight.value;
  } else {
    const resolution = parseResolution(form.resolution);
    if (!resolution) {
      return { error: '请选择分辨率' };
    }
    width = resolution.width;
    height = resolution.height;
  }
  payload.width = width;
  payload.height = height;

  // 负向词两种模式后端都收，UI 只在高级模式提供输入；已经输入的值不静默丢弃。
  const negative = asText(form.negativePrompt);
  if (negative) {
    payload.negative_prompt = negative;
  }

  if (mode !== MODE_ADVANCED) {
    return { payload: payload };
  }

  const seed = parseSeed(form.seed);
  if (seed.error) {
    return { error: seed.error };
  }
  if (seed.value !== undefined) {
    payload.seed = seed.value; // 0 是合法种子，不能因为假值判断被丢掉。
  }

  const steps = parseOptionalNumber(form.steps, {
    label: '步数', min: 1, max: 150, integer: true
  });
  if (steps.error) {
    return { error: steps.error };
  }
  if (steps.value !== undefined) {
    payload.steps = steps.value;
  }

  const cfg = parseOptionalNumber(form.cfg, { label: 'CFG', min: 0, max: 30 });
  if (cfg.error) {
    return { error: cfg.error };
  }
  if (cfg.value !== undefined) {
    payload.cfg = cfg.value;
  }

  const denoise = parseOptionalNumber(form.denoise, {
    label: '降噪', min: 0, max: 1, exclusiveMin: true
  });
  if (denoise.error) {
    return { error: denoise.error };
  }
  if (denoise.value !== undefined) {
    payload.denoise = denoise.value;
  }

  const sampler = asText(form.samplerName);
  if (sampler) {
    payload.sampler_name = sampler;
  }
  const scheduler = asText(form.scheduler);
  if (scheduler) {
    payload.scheduler = scheduler;
  }
  return { payload: payload };
}