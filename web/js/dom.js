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
  if (!element) return;
  element.textContent = message;
  element.classList.toggle('error', error);
}

export function emptyResult(title, text, action = '') {
  return `<div class="empty"><div class="empty-art" aria-hidden="true">
      <span class="empty-ring"></span>
      <svg class="icon"><use href="#i-search"></use></svg>
    </div><h3>${esc(title)}</h3><p>${esc(text)}</p>${action}</div>`;
}

/** Loading placeholder for result grids. */
export function resultSkeleton(count = 8) {
  return `<div class="skeleton-grid" aria-hidden="true">${Array.from({ length: count }, () => `
    <div class="skeleton-card"><div class="skeleton-image"></div>
      <div class="skeleton-lines"><div class="skeleton-line"></div>
        <div class="skeleton-line short"></div><div class="skeleton-line tiny"></div></div>
    </div>`).join('')}</div>`;
}

let noticeTimer;
/** Show a transient message in the fixed toast. */
export function notice(message, error = false) {
  const element = $('#notice');
  const text = $('#notice-text');
  if (!element || !text) return;
  clearTimeout(noticeTimer);
  text.textContent = message;
  element.classList.toggle('error', error);
  element.setAttribute('role', error ? 'alert' : 'status');
  element.hidden = false;
  noticeTimer = setTimeout(() => { element.hidden = true; }, 5200);
}

export function hideNotice() {
  clearTimeout(noticeTimer);
  const element = $('#notice');
  if (element) element.hidden = true;
}

/**
 * Ask for confirmation with the in-page dialog.
 * Resolves false when the dialog is dismissed with Escape.
 */
export function confirmAction({ title, message, confirmLabel = '确认', danger = true }) {
  const dialog = $('#confirm-dialog');
  if (!dialog || typeof dialog.showModal !== 'function') {
    return Promise.resolve(window.confirm(message));
  }
  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  const ok = $('#confirm-ok');
  ok.textContent = confirmLabel;
  ok.className = `button ${danger ? 'danger' : 'primary'}`;
  if (dialog.open) dialog.close();
  dialog.returnValue = '';
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true });
  });
}

/** Render a table; `rows` are already-escaped `<tr>` strings. */
export function table(headers, rows, empty) {
  const head = headers.map((header) => `<th scope="col">${esc(header)}</th>`).join('');
  const body = rows.length
    ? rows.join('')
    : `<tr><td colspan="${headers.length}" class="table-empty">${esc(empty)}</td></tr>`;
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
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
