/**
 * Records page: cursor pagination, filtering, the detail dialog, and edits.
 *
 * Paging uses the last id of the previous page as `after`, so new imports do
 * not shift the rows the user is currently browsing.
 */

import { api } from './api.js';
import { captureEditor, collectCaptureChanges } from './capture.js';
import {
  $, $$, confirmAction, emptyResult, esc, formStatus, imageData, notice, paramsOf, pretty, table, tagValues,
} from './dom.js';
import { emit } from './events.js';
import { CAPTURE_FIELDS, CAPTURE_SOURCE_NAMES, shardLabel } from './labels.js';
import { state } from './state.js';

let detailRequest = 0;

const FILTER_LABELS = {
  name_contains: '文件名', dataset: '数据集', category: '类别', tags: '标签',
  mime: '格式', orientation: '方向',
  camera_make: '相机品牌', camera_model: '相机型号',
  lens_make: '镜头品牌', lens_model: '镜头型号',
  captured_from: '拍摄起日', captured_to: '拍摄止日', capture_source: '信息来源',
  iso_min: 'ISO ≥', iso_max: 'ISO ≤',
  f_number_min: '光圈 ≥', f_number_max: '光圈 ≤',
  focal_length_mm_min: '焦距 ≥', focal_length_mm_max: '焦距 ≤',
  exposure_seconds_min: '曝光 ≥', exposure_seconds_max: '曝光 ≤',
  exposure_bias_ev_min: '曝光补偿 ≥', exposure_bias_ev_max: '曝光补偿 ≤',
};

const FILTER_VALUES = {
  mime: { 'image/jpeg': 'JPEG', 'image/png': 'PNG', 'image/webp': 'WebP' },
  orientation: { landscape: '横图', portrait: '竖图', square: '方图' },
  capture_source: { exif: 'EXIF', manual: '手动维护', none: '无拍摄信息' },
};

export async function renderRecords() {
  const request = ++state.listRequest;
  const form = $('#filter-form');
  const defaultLimit = form?.elements.limit?.options?.[0]?.value || '10';
  const params = new URLSearchParams({
    limit: defaultLimit, ...state.filters, projection: 'card', after: state.cursors[state.pageIndex],
  });
  const content = $('#records-content');
  state.next = null;
  $('#previous-page').disabled = true;
  $('#next-page').disabled = true;
  $('#page-info').textContent = '正在读取图片记录…';
  $('#records-summary').textContent = '';
  content.setAttribute('aria-busy', 'true');
  content.innerHTML = '<div class="loading">正在加载图库…</div>';
  try {
    const { records, next, total, trace } = await api(`/api/images?${params}`);
    if (request !== state.listRequest) return;
    state.next = next;
    renderGallery(content, records);
    const locationCount = trace ? ` · 访问 ${trace.targeted_nodes.length} 个节点` : '';
    $('#records-summary').textContent = `共 ${pretty(total)} 条记录${locationCount}`;
    $('#page-info').textContent = `第 ${state.pageIndex + 1} 页 · 本页 ${records.length} 条`;
  } catch (error) {
    if (request !== state.listRequest) return;
    content.innerHTML = emptyResult('图库加载失败', error.message);
    $('#page-info').textContent = '';
  } finally {
    if (request === state.listRequest) {
      content.removeAttribute('aria-busy');
      $('#previous-page').disabled = state.pageIndex === 0;
      $('#next-page').disabled = !state.next;
    }
  }
}

function renderGallery(content, records) {
  if (!records.length) {
    content.innerHTML = emptyResult('没有符合条件的图片', state.isAdmin
      ? '可清除筛选条件，或导入新的图片。' : '可清除筛选条件后查看图库。');
    return;
  }
  content.innerHTML = `<div class="result-grid gallery-grid">${records.map((record) => `
    <button class="match gallery-card" type="button" data-record="${esc(record.id)}">
      <span class="match-image"><img src="${esc(record.thumbnail_path)}" alt="" loading="lazy"></span>
      <span class="match-meta"><strong title="${esc(record.filename)}">${esc(record.filename)}</strong></span>
      <span class="match-caption">${esc(record.dataset)} · ${esc(record.category)}</span>
    </button>`).join('')}</div>`;
}

/** Go back to the first page and reload the list. */
export function resetRecords() {
  state.cursors = [''];
  state.pageIndex = 0;
  return renderRecords();
}

/** Apply the current filter form and reload from the first page. */
export function applyFilters(form) {
  state.filters = paramsOf(form);
  renderActiveFilters();
  return resetRecords();
}

/** Drop every filter and reload from the first page. */
export function clearFilters() {
  state.filters = {};
  const form = $('#filter-form');
  if (form) form.reset();
  renderActiveFilters();
  return resetRecords();
}

function renderActiveFilters() {
  const container = $('#active-filters');
  if (!container) return;
  const entries = Object.entries(state.filters).filter(([key]) => key !== 'limit');
  container.hidden = entries.length === 0;
  if (!entries.length) {
    container.innerHTML = '';
    return;
  }
  container.innerHTML = `<span>已筛选</span>${entries.map(([key, value]) => {
    const label = FILTER_LABELS[key] || key;
    const shown = (FILTER_VALUES[key]?.[value] || value)
      .replace(/\s+/g, ' ')
      .slice(0, 22);
    return `<span class="filter-chip">${esc(label)}：${esc(shown)}
      <button type="button" data-filter-key="${esc(key)}" aria-label="移除筛选 ${esc(label)}">
        <svg class="icon" aria-hidden="true"><use href="#i-close"></use></svg>
      </button></span>`;
  }).join('')}`;
}

/** Remove one active filter and reload the first page. */
export function removeFilter(key) {
  delete state.filters[key];
  $$(`#filter-form [name="${key}"]`).forEach((input) => { input.value = ''; });
  renderActiveFilters();
  return resetRecords();
}

export function previousPage() {
  if (!state.pageIndex) return undefined;
  state.pageIndex -= 1;
  return renderRecords();
}

export function nextPage() {
  if (!state.next) return undefined;
  state.cursors[++state.pageIndex] = state.next;
  return renderRecords();
}

/** Open the detail dialog for one record id. */
export async function showRecord(id) {
  const request = ++detailRequest;
  const dialog = $('#record-dialog');
  const container = $('#record-detail');
  container.innerHTML = `${detailHeading()}<div class="dialog-scroll"><div class="loading">正在读取图片详情…</div></div>`;
  if (!dialog.open) dialog.showModal();
  try {
    const model = $('#search-model').value || state.library?.model;
    const query = model ? `?${new URLSearchParams({ model })}` : '';
    const record = await api(`/api/images/${encodeURIComponent(id)}${query}`);
    if (request !== detailRequest || !dialog.open) return;
    const restoreFocus = document.activeElement === $('button[data-close]', container);
    container.innerHTML = detailMarkup(record);
    bindDetailForm(record);
    if (restoreFocus) $('button[data-close]', container).focus();
  } catch (error) {
    if (request !== detailRequest || !dialog.open) return;
    container.innerHTML = `${detailHeading()}<div class="dialog-scroll">
      <p class="form-status error" role="status">${esc(error.message)}</p></div>`;
    $('button[data-close]', container).focus();
  }
}

function detailHeading() {
  return `<header class="dialog-head"><div><p class="eyebrow">RECORD</p>
    <h2 id="record-dialog-title">图片详情</h2></div>
    <button type="button" class="close" data-close aria-label="关闭">
      <svg class="icon" aria-hidden="true"><use href="#i-close"></use></svg></button></header>`;
}

function tagList(tags) {
  const list = (tags || []).filter(Boolean);
  if (!list.length) return '—';
  return `<span class="tag-list">${list.map((tag) => `<span class="tag">${esc(tag)}</span>`).join('')}</span>`;
}

function detailMarkup(record) {
  const admin = state.isAdmin && Object.hasOwn(record, 'history');
  const dimensions = record.width && record.height ? ` · ${record.width} × ${record.height} px` : '';
  const size = record.size ? `${(record.size / 1024).toFixed(1)} KiB` : '—';
  return `${detailHeading()}
    <div class="dialog-scroll">
      <div class="record-preview">
        <a class="record-media" href="${esc(record.path)}" target="_blank" rel="noopener" aria-label="在新窗口打开原图">
          <img src="${esc(record.thumbnail_path)}" alt="${esc(record.filename)}">
          <span class="media-open">打开原图<svg class="icon" aria-hidden="true"><use href="#i-external"></use></svg></span>
        </a>
        <div class="record-info">
          <p class="record-sub">${esc(record.dataset)} · ${esc(record.category)}</p>
          <h3 class="record-title">${esc(record.filename)}</h3>
          <div class="record-id">
            <span class="selectable" title="${esc(record.id)}">${esc(record.id)}</span>
            <button type="button" class="icon-button" data-copy="${esc(record.id)}" aria-label="复制图片编号">
              <svg class="icon" aria-hidden="true"><use href="#i-copy"></use></svg>
            </button>
          </div>
          <dl class="meta-grid">
            <div><dt>文件</dt><dd>${esc(record.mime)}${dimensions}</dd></div>
            <div><dt>大小</dt><dd>${esc(size)}</dd></div>
            <div><dt>标签</dt><dd>${tagList(record.tags)}</dd></div>
            ${admin ? `<div><dt>存储位置</dt><dd>节点 ${esc(record.node)} · ${esc(shardLabel(record.shard))}</dd></div>
            <div><dt>数据库</dt><dd>${esc(record.database)}</dd></div>
            <div><dt>更新时间</dt><dd>${esc(new Date(record.updated_at).toLocaleString('zh-CN'))}</dd></div>` : ''}
          </dl>
          <div class="record-query-actions">
            <button type="button" class="button secondary" data-record-query="image">用此图片检索</button>
            <button type="button" class="button secondary" data-record-query="vector" ${record.embedding?.length ? '' : 'disabled'}>用此向量检索</button>
          </div>
        </div>
      </div>
      ${sampleCredit(record.example)}
      ${admin ? editMarkup(record) : captureDetails(record.capture)}
    </div>`;
}

function captureDetails(capture = {}) {
  const fields = CAPTURE_FIELDS.filter(([key]) => capture[key] != null).map(([key, label]) =>
    `<div><dt>${esc(label)}</dt><dd>${esc(capture[key])}</dd></div>`).join('');
  return `<section class="record-section" aria-label="拍摄信息"><h3>拍摄信息</h3>
    <p class="subtle">${esc(CAPTURE_SOURCE_NAMES[capture.source] || '暂无拍摄信息')}</p>
    ${fields ? `<dl class="capture-grid">${fields}</dl>` : ''}</section>`;
}

function editMarkup(record) {
  return `<form id="edit-form">
      <div class="field-grid">
        <label class="field">数据集 <input name="dataset" list="record-datasets" value="${esc(record.dataset)}" required maxlength="80"></label>
        <label class="field">类别 <input name="category" required maxlength="80" value="${esc(record.category)}"></label>
      </div>
      <datalist id="record-datasets"></datalist>
      <label class="field">文件名 <input name="filename" required maxlength="160" value="${esc(record.filename)}"></label>
      <label class="field">标签 <input name="tags" maxlength="1024" value="${esc(record.tags?.join(', '))}" placeholder="用中英文逗号分隔"></label>
      <label class="field">替换图片 <input type="file" name="replacement" accept="image/jpeg,image/png,image/webp"></label>
      ${captureEditor(record.capture)}
      <details class="embedding"><summary>查看或修改向量（${record.dimension} 维）</summary>
        <p class="subtle">${esc(record.model)} · ${record.embedding?.length ? '粘贴 JSON 数组可替换向量。' : '该图片尚无此模型的向量。'}</p>
        <button type="button" class="button secondary" id="load-vector">载入当前向量</button>
        <textarea name="vector" rows="4" aria-label="特征向量 JSON" placeholder="[0.12, …]"></textarea></details>
      <p id="edit-status" class="form-status" role="status"></p>
      <div class="dialog-actions">
        <button type="button" id="delete-record" class="button danger">删除记录</button>
        <button type="submit" class="button primary">保存修改</button>
      </div>
    </form>${revisionMarkup(record.history || [])}`;
}

function revisionMarkup(history) {
  if (!history.length) return '';
  const actions = { import: '导入', migration: '迁移基线', update: '编辑' };
  const fields = { filename: '文件名', dataset: '数据集', category: '类别', tags: '标签', capture: '拍摄信息', file: '文件内容', embedding: '向量' };
  const rows = history.map(({ revision, action, changed_fields: changed, snapshot, recorded_at: time }) => `<tr>
    <td>${revision}</td><td>${esc(actions[action])}</td><td>${esc(changed.map((field) => fields[field] || field).join('、') || '—')}</td>
    <td>${esc(snapshot.dataset)} / ${esc(snapshot.category)}</td><td>${esc(snapshot.tags.join('、') || '—')}</td>
    <td>${esc(new Date(time).toLocaleString('zh-CN'))}</td></tr>`);
  return `<details class="embedding revision-history"><summary>最近 ${history.length} 条修订记录</summary>
    <div class="table-wrap">${table(['版本', '类型', '变更字段', '数据集 / 类别', '标签', '时间'], rows)}</div></details>`;
}

function sampleCredit(example) {
  if (!example) return '';
  if (example.kind === 'synthetic') {
    return `<p class="sample-credit subtle">记录来源 · ${esc(example.dataset)} 合成示例</p>`;
  }
  return `<p class="sample-credit subtle">案例来源 ·
    <a href="${esc(example.source)}" target="_blank" rel="noopener">${esc(example.name)}</a> ·
    ${esc(example.author)} ·
    <a href="${esc(example.license_url || example.source)}" target="_blank" rel="noopener">${esc(example.license)}</a></p>`;
}

function bindDetailForm(record) {
  const form = $('#edit-form');
  $$('[data-record-query]').forEach((button) => button.addEventListener('click', () => {
    $('#record-dialog').close();
    emit('record-query', { record, mode: button.dataset.recordQuery });
  }));
  if (!form) return;
  $('#record-datasets').replaceChildren(
    ...(state.library?.datasets || []).map((name) => new Option(name, name)));

  const captureInputs = $$('[data-capture]', form);
  const captureBefore = new Map(captureInputs.map((input) => [input, input.value]));
  const source = $('#capture-source');
  const sourceText = source.textContent;

  form.elements.replacement.addEventListener('change', () => {
    const replacing = form.elements.replacement.files.length > 0;
    captureInputs.forEach((input) => { input.disabled = replacing; });
    source.textContent = replacing
      ? '保存时从新文件重新提取 EXIF，原拍摄信息会被替换。'
      : sourceText;
  });

  $('#load-vector').disabled = !record.embedding;
  $('#load-vector').addEventListener('click', () => {
    form.elements.vector.value = JSON.stringify(record.embedding);
  });
  $('#delete-record').addEventListener('click', () => removeRecord(record));
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    saveRecord(form, record, captureBefore);
  });
}

async function saveRecord(form, record, captureBefore) {
  const status = $('#edit-status');
  const button = $('button[type="submit"]', form);
  button.disabled = true;
  formStatus(status, '正在保存…');
  try {
    const { vector, tags, ...values } = paramsOf(form);
    const patch = Object.fromEntries(Object.entries(values).filter(([key, value]) => record[key] !== value));
    const names = tagValues(tags || '');
    const existing = new Set(record.tags || []);
    if (names.length !== existing.size || names.some((name) => !existing.has(name))) patch.tags = names;
    const capture = collectCaptureChanges($$('[data-capture]', form), captureBefore);
    if (Object.keys(capture).length) patch.capture = capture;

    const replacement = form.elements.replacement.files[0];
    if (replacement) patch.image = await imageData(replacement);
    if (vector) {
      patch.vector = JSON.parse(vector);
      patch.model = record.model;
    }
    if (!Object.keys(patch).length) {
      formStatus(status, '没有需要保存的修改。');
      return;
    }

    await api(`/api/images/${encodeURIComponent(record.id)}`, 'PATCH',
      { ...patch, expected_revision: record.revision });
    $('#record-dialog').close();
    notice('记录已更新');
    await emit('data-changed');
  } catch (error) {
    formStatus(status, error instanceof SyntaxError ? '向量需要合法的 JSON 数组。' : error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function removeRecord(record) {
  const confirmed = await confirmAction({
    title: '删除这条记录？',
    message: `「${record.filename}」及其原图、向量和拍摄信息会从所属存储节点删除，且无法恢复。`,
    confirmLabel: '删除记录',
  });
  if (!confirmed) return;
  try {
    await api(`/api/images/${encodeURIComponent(record.id)}?expected_revision=${record.revision}`, 'DELETE');
    $('#record-dialog').close();
    notice('记录已删除');
    await emit('data-changed');
  } catch (error) {
    formStatus($('#edit-status'), error.message, true);
  }
}
