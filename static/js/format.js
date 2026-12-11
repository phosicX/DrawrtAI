// 时间展示的唯一实现（#50 / #51 / #53 共用）：后端统一发 naive UTC（ADR-0006 §5），
// 补 Z 之后按浏览器时区展示到分钟。admin.js / gallery.js / messages.js 都从这里 import。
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
