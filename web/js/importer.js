/**
 * Image import and the bundled demo datasets.
 *
 * Uploads are sent a few files per request so one oversized or broken image
 * does not stop the rest of a batch.
 */

import { api } from './api.js';
import { $, $$, bytes, esc, formStatus, imageData, notice, paramsOf, tagValues } from './dom.js';
import { emit } from './events.js';
import { useQuery } from './search.js';
import { state } from './state.js';

const RECORDS_PER_REQUEST = 4;
const uploadTokens = new WeakMap();

/** Load the photo-case manifest and render its cards and credits. */
export async function loadPhotoCases() {
  try {
    const { dataset, categories } = await api('/api/demo/photos');
    state.photoCases = { dataset, categories };
    const total = categories.reduce((count, group) => count + group.references.length, 0);
    $('#photo-cases-description').textContent =
      `选择下方图片开始体验 · ${categories.length} 类场景，${total} 张参考照片`;
    $('#category-options').replaceChildren(...categories.map(({ category }) => new Option(category)));

    $('#case-grid').innerHTML = categories.map(({ category, query }) => `
      <button type="button" class="case-card" data-source="/demo/photos/${esc(query.filename)}"
        data-name="${esc(query.name)}" title="${esc(query.name)}" aria-pressed="false">
        <img src="/demo/photos/${esc(query.filename)}" alt="" loading="lazy">
        <span class="case-caption"><strong>${esc(category)}</strong><small>${esc(query.name)}</small></span>
      </button>`).join('');

    $('#photo-credits').innerHTML = categories.map(({ category, query, references }) => `
      <div><h3>${esc(category)}</h3><ul>${[query, ...references].map((photo) => `
        <li><a href="${esc(photo.source)}" target="_blank" rel="noopener">${esc(photo.name)}</a> ·
          ${esc(photo.author)} ·
          <a href="${esc(photo.license_url || photo.source)}" target="_blank" rel="noopener">${esc(photo.license)}</a></li>`).join('')}
      </ul></div>`).join('');
    $('#photo-cases').hidden = false;
  } catch (error) {
    notice(`实拍案例加载失败。 ${error.message}`, true);
  }
}

/** Choose a photo case as the query image and scope the search to its dataset. */
export function selectPhotoCase(event) {
  const card = event.target.closest('.case-card');
  if (!card) return;
  useQuery(card.dataset.source, card.dataset.name);

  const form = $('#search-form');
  const dataset = state.photoCases?.dataset;
  if (state.library?.datasets.includes(dataset)) {
    form.elements.dataset.value = dataset;
    formStatus($('#photo-import-status'));
  } else {
    formStatus($('#photo-import-status'), state.isAdmin
      ? '已选用查询图。导入实拍案例后可在案例库内检索。'
      : '已选用查询图。当前将在已有图库中检索相似图片。');
  }
}

/** Import the reference photos of the bundled case library. */
export async function importPhotoCases(event) {
  const button = event.currentTarget;
  const status = $('#photo-import-status');
  button.disabled = true;
  formStatus(status, '正在导入实拍案例…');
  try {
    const { inserted, existing } = await api('/api/demo/photos', 'POST', {});
    await emit('data-changed');

    const dataset = state.photoCases?.dataset;
    if ($('.case-card[aria-pressed="true"]') && state.library?.datasets.includes(dataset)) {
      $('#search-form').elements.dataset.value = dataset;
    }
    formStatus(status, `实拍案例库已就绪。新增 ${inserted} 张，已有 ${existing} 张。`);
  } catch (error) {
    formStatus(status, error.message, true);
  } finally {
    button.disabled = false;
  }
}

/** Import the reproducible synthetic images used by the sharding experiments. */
export async function importSynthetic(event) {
  const button = event.currentTarget;
  const label = $('.button-label', button);
  const original = label ? label.textContent : '';
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  if (label) label.textContent = '正在导入…';
  try {
    const response = await api('/api/demo', 'POST', {});
    notice(`合成示例已就绪。新增 ${response.inserted} 张，已有 ${response.existing} 张。`);
    await emit('data-changed');
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
    button.removeAttribute('aria-busy');
    if (label) label.textContent = original;
  }
}

/** Show the number and total size of the files selected in the import dialog. */
export function updateImportSummary() {
  const input = $('#import-form')?.elements.files;
  const summary = $('#import-file-summary');
  if (!input || !summary) return;
  const files = [...input.files];
  if (!files.length) {
    summary.textContent = '';
    summary.hidden = true;
    return;
  }
  const total = files.reduce((sum, file) => sum + file.size, 0);
  summary.innerHTML = `已选择 <strong>${files.length}</strong> 张图片 · 共 ${bytes(total)}`;
  summary.hidden = false;
}

/** Submit the import dialog, reporting each failed file separately. */
export async function importImages(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const status = $('#import-report');
  const button = $('button[type="submit"]', form);
  if (button.disabled) return;
  const entries = [...form.elements.files.files];
  if (!entries.length) {
    formStatus(status, '请先选择至少一张图片。', true);
    form.elements.files.focus();
    return;
  }
  const options = paramsOf(form);
  options.tags = tagValues(options.tags || '');
  const progress = $('#import-progress');
  const controls = $$('input:enabled, select:enabled, button[type="submit"]', form);
  let inserted = 0;
  let existing = 0;
  const errors = [];

  controls.forEach((control) => { control.disabled = true; });
  button.setAttribute('aria-busy', 'true');
  progress.max = entries.length;
  progress.value = 0;
  progress.hidden = false;
  formStatus(status, `正在导入 0 / ${entries.length} 张…`);
  for (let offset = 0; offset < entries.length; offset += RECORDS_PER_REQUEST) {
    const names = [];
    const files = [];
    for (const file of entries.slice(offset, offset + RECORDS_PER_REQUEST)) {
      try {
        if (!uploadTokens.has(file)) uploadTokens.set(file, crypto.randomUUID());
        files.push({ filename: file.name, image: await imageData(file), request_id: uploadTokens.get(file) });
        names.push(file.name);
      } catch (error) {
        errors.push(`${file.name} · ${error.message}`);
      }
    }
    if (files.length) {
      try {
        const response = await api('/api/images/import', 'POST', { ...options, files });
        response.results.forEach((result) => {
          if (result.error) errors.push(`${names[result.index]} · ${result.error}`);
          else if (result.inserted) inserted += 1;
          else existing += 1;
        });
      } catch (error) {
        names.forEach((name) => errors.push(`${name} · ${error.message}`));
      }
    }
    progress.value = Math.min(offset + RECORDS_PER_REQUEST, entries.length);
    formStatus(status, `正在导入 ${progress.value} / ${entries.length} 张…`);
  }

  progress.hidden = true;
  formStatus(status, `新增 ${inserted} 张，已有 ${existing} 张，失败 ${errors.length} 张。`
    + `${errors.length ? `\n${errors.join('\n')}` : ''}`, errors.length > 0);
  if (!errors.length) {
    form.elements.files.value = '';
    updateImportSummary();
  }
  controls.forEach((control) => { control.disabled = false; });
  button.removeAttribute('aria-busy');
  await emit('data-changed');
}
