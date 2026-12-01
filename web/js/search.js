/**
 * Search page: choose an image or a raw vector, run the query, and render the
 * ranked result cards plus the distributed execution trace.
 */

import { api, fetchBlob } from './api.js';
import { $, $$, bytes, emptyResult, esc, formStatus, imageData, imageFileError, paramsOf, pretty, table } from './dom.js';
import { state } from './state.js';

const SEARCH_PLANS = {
  broadcast: '全节点广播 · 完整摘要',
  horizontal: '水平裁剪 · 完整摘要',
  optimized: '水平裁剪 + 垂直投影',
};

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

function renderTrace(trace) {
  const nodes = trace.targeted_nodes.length ? `节点 ${trace.targeted_nodes.join('、')}` : '无匹配节点';
  const sites = trace.targeted_sites.length ? `站点 ${trace.targeted_sites.join('、')}` : '无匹配站点';
  const fragments = trace.selected_fragments === null ? '全部本地分片' : `命中 ${trace.selected_fragments} 个逻辑分片`;
  const merge = trace.global_merge ? '跨节点归并 Top-K' : '直接返回';
  $('#trace-summary').textContent = `${nodes} · ${sites} · ${fragments} · ${merge} · 回传 ${bytes(trace.response_bytes)}`;
  const delays = $('#trace-site-delays');
  delays.hidden = !trace.site_delay_enabled;
  if (trace.site_delay_enabled) {
    const sampled = trace.nodes.map(({ node, simulated_delay_ms }) => `节点 ${node} ${simulated_delay_ms} ms`);
    delays.textContent = `跨站请求 ${trace.cross_site_requests} 次 · 查询 ${trace.elapsed_ms} ms`
      + (sampled.length ? ` · 各节点模拟延迟 ${sampled.join('、')}` : '');
  }
  renderComparison(trace.comparison, trace.site_delay_enabled);
  $('#trace-panel').hidden = false;
}

function renderComparison(comparison, showDelay) {
  $('#trace-comparison').hidden = !comparison;
  if (!comparison) return;
  const equivalent = comparison.every((plan) => plan.same_results);
  $('#comparison-result').textContent = equivalent
    ? '三种计划的 Top-K 图片顺序与分数一致。回传量为存储节点的 HTTP 响应正文。'
    : '三次执行的 Top-K 有差异。请暂停导入或编辑后，再执行对照。';
  const rows = comparison.map((plan) => `<tr><th scope="row">${esc(SEARCH_PLANS[plan.plan])}</th>
    <td>${plan.targeted_nodes.length} / ${plan.targeted_sites.length}</td>
    ${showDelay ? `<td>${plan.cross_site_requests}</td><td>${pretty(plan.elapsed_ms)} ms</td>` : ''}
    <td>${pretty(plan.scored)}</td>
    <td>${bytes(plan.response_bytes)}</td><td>${plan.same_results ? '一致' : '有差异'}</td></tr>`);
  $('#comparison-table').innerHTML = table(
    ['计划', '节点数 / 站点数', ...(showDelay ? ['跨站请求', '查询耗时'] : []), '评分向量', '回传量', '与优化结果'], rows,
  );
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
  delete payload.compare;
  delete payload.vector_text;
  const compare = state.isAdmin && form.elements.compare.checked;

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
  formStatus(status, compare ? '正在执行三种查询计划…' : '正在检索…');
  $('#trace-panel').hidden = true;
  $('#result-count').textContent = '';
  const results = $('#results');
  results.setAttribute('aria-busy', 'true');
  results.innerHTML = '<div class="loading">正在检索相似图片…</div>';

  try {
    if (!vectorMode) payload.image = await imageData(await querySource(source));
    const { records, trace } = await api('/api/search', 'POST', { ...payload, compare, projection: 'card' });
    renderResults(records, trace);
    if (trace) renderTrace(trace);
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
