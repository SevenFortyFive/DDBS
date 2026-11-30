/**
 * Small DOM, formatting, and form helpers shared by every page module.
 */

export const $ = (selector, parent = document) => parent.querySelector(selector);
export const $$ = (selector, parent = document) => [...parent.querySelectorAll(selector)];

/** Escape a value before interpolating it into an HTML template. */
export function esc(value) {
  const replacements = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, (char) => replacements[char]);
}

/** Format an integer for the Chinese UI, or an em dash for missing values. */
export function pretty(value) {
  return typeof value === 'number' ? value.toLocaleString('zh-CN') : '—';
}

/** Format a byte count with a readable unit. */
export function bytes(value) {
  if (typeof value !== 'number') return '—';
  if (value < 1024) return `${value} B`;
  const units = ['KiB', 'MiB', 'GiB'];
  let size = value / 1024;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return `${size.toFixed(1)} ${units[index]}`;
}

/** Read form controls into a plain object, dropping empty values. */
export function paramsOf(form) {
  return Object.fromEntries([...new FormData(form)]
    .filter(([, value]) => typeof value === 'string' && value.trim())
    .map(([key, value]) => [key, value.trim()]));
}

export function tagValues(value) {
  return [...new Set(value.split(/[,，]/).map((name) => name.trim()).filter(Boolean))];
}

/** Set the text and error state of a status paragraph. */
export function formStatus(element, message = '', error = false) {
  element.textContent = message;
  element.classList.toggle('error', error);
}

let noticeTimer;
/** Show a transient message in the fixed bottom-right toast. */
export function notice(message, error = false) {
  const element = $('#notice');
  clearTimeout(noticeTimer);
  element.textContent = message;
  element.classList.toggle('error', error);
  element.hidden = false;
  noticeTimer = setTimeout(() => { element.hidden = true; }, 4600);
}

/** Render a table; `rows` are already-escaped `<tr>` strings. */
export function table(headers, rows, empty) {
  const head = headers.map((header) => `<th scope="col">${esc(header)}</th>`).join('');
  const body = rows.length
    ? rows.join('')
    : `<tr><td colspan="${headers.length}" class="table-empty">${esc(empty)}</td></tr>`;
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/** Render the empty state used by the search result panel. */
export function emptyResult(title, text) {
  return `<div class="empty"><div class="empty-icon" aria-hidden="true"><i class="icon icon-search"></i></div><h3>${esc(title)}</h3><p>${esc(text)}</p></div>`;
}

export function imageFileError(file) {
  if (!file || file.size > 5 * 1024 * 1024 || !file.size) {
    return '图片须大于 0 且不超过 5 MiB。';
  }
  if (file.type && !['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
    return '请选择 JPEG、PNG 或 WebP 图片。';
  }
  return '';
}

/** Validate a file and resolve to its base64 payload (without the data URL prefix). */
export function imageData(file) {
  const error = imageFileError(file);
  if (error) return Promise.reject(new Error(error));
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.onerror = () => reject(new Error('无法读取图片'));
    reader.readAsDataURL(file);
  });
}
