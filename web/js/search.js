/**
 * Search page: choose an image or a raw vector, run the query, and render the
 * ranked result cards plus the distributed execution trace.
 */

import { api, fetchBlob } from './api.js';
import { $, $$, emptyResult, esc, formStatus, imageData, imageFileError, paramsOf, pretty, table } from './dom.js';
import { MODEL_NAMES, STRATEGY_NAMES } from './labels.js';
import { state } from './state.js';

/** Remember the chosen query image (a File, or a same-origin image URL). */
export function useQuery(source, name, preview = source) {
  const input = $('#query-file');
  input.value = '';
  if (source instanceof File) {
    const error = imageFileError(source);
    if (error) {
      formStatus($('#search-status'), error, true);
      return;
    }
  }
  if (state.preview) URL.revokeObjectURL(state.preview);
  state.preview = source instanceof File ? URL.createObjectURL(source) : null;
  state.query = source;
  $('#query-preview').src = state.preview || preview;
  $('#query-preview').hidden = false;
  $('#query-filename').textContent = name;
  $('#query-filename').title = name;
  $('#query-selection').hidden = false;
  $('#drop-content').hidden = true;
  updateSelectedImage();
  setQueryMode('image');
}

export function clearQuery() {
  if (state.preview) URL.revokeObjectURL(state.preview);
  state.preview = null;
  state.query = null;
  $('#query-preview').removeAttribute('src');
  $('#query-preview').hidden = true;
  $('#query-selection').hidden = true;
  $('#drop-content').hidden = false;
  updateSelectedImage();
  formStatus($('#search-status'));
  $('#query-file').focus();
}

function updateSelectedImage() {
  $$('#case-grid button, #samples button').forEach((button) =>
    button.setAttribute('aria-pressed', String(button.dataset.source === state.query)));
}

export function useRecordQuery(record, mode) {
  if (mode === 'vector') {
    $('#search-model').value = record.model;
    $('#query-vector-text').value = JSON.stringify(record.embedding);
    setQueryMode('vector');
  } else {
    useQuery(record.path, record.filename, record.thumbnail_path);
  }
}

/** Switch the query editor between an image and a raw vector. */
export function setQueryMode(mode) {
  state.queryMode = mode;
  $$('[data-query-mode]').forEach((button) => {
    const selected = button.dataset.queryMode === mode;
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
  });
  $$('[data-query-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.queryPanel !== mode;
  });
  const prompt = $('#search-prompt');
  if (prompt) {
    const vector = mode === 'vector';
    $('h3', prompt).textContent = vector ? '输入查询向量开始检索' : '选择一张图片开始检索';
    $('p', prompt).textContent = vector
      ? '粘贴 JSON 数组，或使用图库记录的向量。'
      : '可上传图片、试用实拍案例，或从图库选择一张图片。';
  }
  updateVectorHint();
  formStatus($('#search-status'));
}

/** Show the vector length required by the selected model. */
export function updateVectorHint() {
  const model = $('#search-model').value || state.library?.model;
  const dimension = queryDimension(model);
  $('#vector-dimension').textContent = dimension
    ? `当前算法需要 ${dimension} 个数值。`
    : '选择模型后会显示所需维度。';
}

function queryDimension(model) {
  return state.library?.models?.[model]
    ?? (model === state.library?.model ? state.library?.dimension : undefined);
}

/** Parse the pasted vector and reject values the API would refuse. */
function parseVector(text, dimension) {
  const trimmed = text.trim();
  if (!trimmed) throw new Error('请粘贴查询向量，或切换到以图搜图。');
  let values;
  try {
    values = JSON.parse(trimmed);
  } catch {
    throw new Error('查询向量需要合法的 JSON 数组。');
  }
  if (!Array.isArray(values) || values.length === 0
      || !values.every((value) => typeof value === 'number' && Number.isFinite(value))) {
    throw new Error('查询向量须为非空数值数组。');
  }
  if (dimension && values.length !== dimension) {
    throw new Error(`当前算法需要 ${dimension} 维向量，实际输入 ${values.length} 维。`);
  }
  return values;
}

/** Resolve the current query image to bytes, fetching library images first. */
async function querySource(source) {
  if (typeof source === 'string') return fetchBlob(source);
  return source;
}

function renderResults(records, trace) {
  $('#result-count').textContent = `返回 ${records.length} 张${trace ? ` · 评分 ${pretty(trace.scored)} 张` : ''}`;
  $('#results').innerHTML = records.length
    ? `<div class="result-grid">${records.map((record, index) => `
        <button type="button" class="match" data-record="${esc(record.id)}">
          <span class="match-image"><img src="${esc(record.thumbnail_path)}" alt="" loading="lazy">
            <span>${index + 1}</span></span>
          <span class="match-meta"><strong title="${esc(record.filename)}">${esc(record.filename)}</strong>
            <b aria-label="相似度 ${record.score.toFixed(3)}" title="相似度">${record.score.toFixed(3)}</b></span>
          <span class="match-caption">${esc(record.dataset)} · ${esc(record.category)}${trace ? ` · 节点 ${record.node}` : ''}</span>
        </button>`).join('')}</div>`
    : emptyResult('找不到符合条件的记录', '可调整筛选条件后重新检索。');
}

/** Render the per-node execution details of one search. */
export function renderTrace(trace) {
  const metrics = [
    ['访问节点', trace.targeted_nodes.length],
    ['跳过节点', trace.pruned_nodes.length],
    ['评分向量', trace.scored],
    ['回传候选', trace.sent_candidates],
    ['查询耗时', `${trace.elapsed_ms} ms`],
  ];
  $('#trace-strategy').textContent = STRATEGY_NAMES[trace.strategy] || trace.strategy;
  $('#trace-summary').textContent = trace.pruned_nodes.length
    ? `分片裁剪跳过 ${trace.pruned_nodes.map((node) => `节点 ${node}`).join('、')}`
    : '本次查询覆盖所有存储节点';
  $('#trace-metrics').innerHTML = metrics
    .map(([name, value]) => `<div><span>${name}</span><strong>${esc(value)}</strong></div>`).join('');

  const shards = (node) => node.shards
    ? node.shards.map((id) => `s${String(id).padStart(2, '0')}`).join('、')
    : '全部本地分片';
  const rows = trace.nodes.map((node) => `<tr><td>节点 ${node.node}</td><td>${shards(node)}</td>
    <td>${node.scored}</td><td>${node.returned}</td><td>${node.local_ms} ms</td><td>${node.rpc_ms} ms</td></tr>`);
  $('#trace-table').innerHTML = table(['存储节点', '查询分片', '评分记录', '回传候选', '本地执行', '请求耗时'],
    rows, '路由表中没有符合条件的分片。');
  $('#trace-timing').textContent =
    `${MODEL_NAMES[trace.model] || trace.model}（${trace.dimension} 维） · 特征准备 ${trace.prepare_ms} ms · `
    + `全局归并 ${trace.merge_ms} ms · ${trace.execution === 'parallel' ? '并行调度' : '串行调度'}`;
  $('#trace-panel').hidden = false;
}

export async function search(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const status = $('#search-status');
  const button = $('button[type="submit"]', form);
  if (button.disabled) return;
  const payload = paramsOf(form);
  const source = state.query;
  const vectorMode = state.queryMode === 'vector';
  delete payload.serial;
  delete payload.vector_text;
  const serial = state.isAdmin && form.elements.serial.checked;

  try {
    if (vectorMode) {
      payload.vector = parseVector($('#query-vector-text').value, queryDimension(payload.model || state.library?.model));
    } else if (!source) {
      throw new Error('请先选一张查询图片，或切换到按向量检索。');
    }
  } catch (error) {
    formStatus(status, error.message, true);
    (vectorMode ? $('#query-vector-text') : $('#query-file')).focus();
    return;
  }

  button.disabled = true;
  formStatus(status, '正在检索…');
  $('#trace-panel').hidden = true;
  $('#result-count').textContent = '';
  const results = $('#results');
  results.setAttribute('aria-busy', 'true');
  results.innerHTML = '<div class="loading">正在检索相似图片…</div>';

  try {
    if (!vectorMode) payload.image = await imageData(await querySource(source));
    const { records, trace, model, dimension } =
      await api('/api/search', 'POST', { ...payload, serial });
    renderResults(records, trace);
    if (trace) renderTrace({ ...trace, model, dimension });
    formStatus(status);
    if (state.page === 'search' && matchMedia('(max-width: 800px)').matches
        && [button, document.body].includes(document.activeElement)) {
      $('.result-panel').focus();
    }
  } catch (error) {
    results.innerHTML = emptyResult('本次查询未完成', error.message);
    formStatus(status, error.message, true);
  } finally {
    results.removeAttribute('aria-busy');
    button.disabled = false;
  }
}
