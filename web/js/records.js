/**
 * Records page: cursor pagination, filtering, the detail dialog, and edits.
 *
 * Paging uses the last id of the previous page as `after`, so new imports do
 * not shift the rows the user is currently browsing.
 */

import { api } from './api.js';
import { captureEditor, collectCaptureChanges } from './capture.js';
import { $, $$, emptyResult, esc, formStatus, imageData, notice, paramsOf, pretty, table, tagValues } from './dom.js';
import { emit } from './events.js';
import { CAPTURE_FIELDS, CAPTURE_SOURCE_NAMES, shardLabel } from './labels.js';
import { state } from './state.js';

let recordView = 'grid';
let pageRecords = null;
let detailRequest = 0;

export async function renderRecords() {
  const request = ++state.listRequest;
  const defaultLimit = $('#filter-form').elements.limit.options[0].value;
  const params = new URLSearchParams({ limit: defaultLimit, ...state.filters, after: state.cursors[state.pageIndex] });
  const content = $('#records-content');
  pageRecords = null;
  state.next = null;
  $('#previous-page').disabled = true;
  $('#next-page').disabled = true;
  $('#page-info').textContent = '正在读取图片记录…';
  content.setAttribute('aria-busy', 'true');
  content.innerHTML = '<div class="loading">正在加载图库…</div>';
  try {
    const { records, next, total, trace } = await api(`/api/images?${params}`);
    if (request !== state.listRequest) return;
    state.next = next;
    pageRecords = records;
    renderRecordView();
    const locationCount = trace ? ` · 访问 ${trace.targeted_nodes.length} 个节点` : '';
    $('#page-info').textContent =
      `第 ${state.pageIndex + 1} 页 · 本页 ${records.length} / 共 ${pretty(total)} 条${locationCount}`;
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

export function setRecordView(view) {
  if (recordView === view) return;
  recordView = view;
  $$('[data-record-view]').forEach((button) =>
    button.setAttribute('aria-pressed', String(button.dataset.recordView === view)));
  renderRecordView();
}

function renderRecordView() {
  if (!pageRecords) return;
  const content = $('#records-content');
  if (!pageRecords.length) {
    content.innerHTML = emptyResult('没有符合条件的图片', state.isAdmin
      ? '可清除筛选条件，或导入图片。' : '可清除筛选条件后查看图库。');
  } else if (recordView === 'list') {
    const showStorage = state.isAdmin && Object.hasOwn(pageRecords[0], 'node');
    const rows = pageRecords.map((record) => `<tr>
      <td><button class="record-name" type="button" data-record="${esc(record.id)}">
        <img src="${esc(record.thumbnail_path)}" alt="" loading="lazy">
        <span><strong>${esc(record.filename)}</strong><small>${esc(record.id)}</small></span></button></td>
      <td>${esc(record.dataset)}</td><td>${esc(record.category)}</td><td>${esc(record.tags?.join('、') || '—')}</td>
      <td>${esc(record.capture.captured_at?.slice(0, 10) || '—')}</td>
      <td>${esc(cameraLabel(record.capture))}</td>
      ${showStorage ? `<td>节点 ${record.node} · ${esc(record.database)} · ${shardLabel(record.shard)}</td>` : ''}
      <td><button class="text-button" type="button" data-record="${esc(record.id)}">详情</button></td>
    </tr>`);
    content.innerHTML = `<div class="table-wrap">${table(
      ['图片与编号', '数据集', '类别', '标签', '拍摄日期', '相机', ...(showStorage ? ['存储路径'] : []), '操作'], rows)}</div>`;
  } else {
    content.innerHTML = `<div class="result-grid gallery-grid">${pageRecords.map((record) => `
      <button class="match gallery-card" type="button" data-record="${esc(record.id)}">
        <span class="match-image"><img src="${esc(record.thumbnail_path)}" alt="" loading="lazy"></span>
        <span class="match-meta"><strong title="${esc(record.filename)}">${esc(record.filename)}</strong></span>
        <span class="match-caption">${esc(record.dataset)} · ${esc(record.category)}</span>
      </button>`).join('')}</div>`;
  }
}

function cameraLabel(capture) {
  return capture.camera_model || capture.camera_make || '—';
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
  return resetRecords();
}

/** Drop every filter and reload from the first page. */
export function clearFilters() {
  state.filters = {};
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
  container.innerHTML = `${detailHeading()}<div class="loading" role="status">正在读取图片详情…</div>`;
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
    container.innerHTML = `${detailHeading()}<p class="form-status error" role="status">${esc(error.message)}</p>`;
    $('button[data-close]', container).focus();
  }
}

function detailHeading() {
  return `<div class="section-heading"><h2>图片详情</h2>
    <button type="button" class="close" data-close aria-label="关闭">×</button></div>`;
}

function detailMarkup(record) {
  const admin = state.isAdmin && Object.hasOwn(record, 'history');
  const dimensions = record.width && record.height ? ` · ${record.width} × ${record.height} px` : '';
  return `${detailHeading()}
    <div class="record-preview">
      <a href="${esc(record.path)}" target="_blank" rel="noopener" aria-label="打开原图">
        <img src="${esc(record.thumbnail_path)}" alt="${esc(record.filename)}"></a>
      <dl>
        <div><dt>文件名</dt><dd>${esc(record.filename)}</dd></div>
        <div><dt>图片编号</dt><dd class="selectable">${esc(record.id)}</dd></div>
        <div><dt>文件</dt><dd>${esc(record.mime)}${dimensions} · ${(record.size / 1024).toFixed(1)} KiB</dd></div>
        ${admin ? `<div><dt>存储路径</dt><dd>节点 ${record.node} · ${esc(record.database)} · ${shardLabel(record.shard)}</dd></div>
        <div><dt>SHA-256</dt><dd class="selectable">${esc(record.sha256)}</dd></div>
        <div><dt>更新时间</dt><dd>${esc(new Date(record.updated_at).toLocaleString('zh-CN'))}</dd></div>` : `
        <div><dt>数据集 / 类别</dt><dd>${esc(record.dataset)} / ${esc(record.category)}</dd></div>
        <div><dt>标签</dt><dd>${esc(record.tags.join('、') || '—')}</dd></div>`}
      </dl>
    </div>
    <div class="record-query-actions">
      <button type="button" class="button secondary" data-record-query="image">用此图片检索</button>
      <button type="button" class="button secondary" data-record-query="vector" ${record.embedding?.length ? '' : 'disabled'}>用此向量检索</button>
    </div>
    ${sampleCredit(record.example)}
    ${admin ? editMarkup(record) : captureDetails(record.capture)}`;
}

function captureDetails(capture) {
  const fields = CAPTURE_FIELDS.filter(([key]) => capture[key] != null).map(([key, label]) =>
    `<div><dt>${esc(label)}</dt><dd>${esc(capture[key])}</dd></div>`).join('');
  return `<section class="record-capture" aria-label="拍摄信息"><h3>拍摄信息</h3>
    <p class="subtle">${esc(CAPTURE_SOURCE_NAMES[capture.source])}</p>
    ${fields ? `<dl class="capture-grid">${fields}</dl>` : ''}</section>`;
}

function editMarkup(record) {
  return `<form id="edit-form">
      <label class="field">文件名 <input name="filename" required maxlength="160" value="${esc(record.filename)}"></label>
      <div class="field-grid">
        <label class="field">数据集 <input name="dataset" list="record-datasets" value="${esc(record.dataset)}" required maxlength="80"></label>
        <datalist id="record-datasets"></datalist>
        <label class="field">类别 <input name="category" required maxlength="80" value="${esc(record.category)}"></label>
      </div>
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
  if (!confirm(`删除「${record.filename}」？`)) return;
  try {
    await api(`/api/images/${encodeURIComponent(record.id)}?expected_revision=${record.revision}`, 'DELETE');
    $('#record-dialog').close();
    notice('记录已删除');
    await emit('data-changed');
  } catch (error) {
    formStatus($('#edit-status'), error.message, true);
  }
}
