/**
 * Cluster status: model options, dataset selectors, node cards, and routes.
 *
 * Ordinary users load library metadata; administrators also load diagnostics.
 */

import { api } from './api.js';
import { $, $$, bytes, esc, notice, pretty, table } from './dom.js';
import { MODEL_NAMES, RESNET_MODEL, STRATEGY_NAMES, shardLabel } from './labels.js';
import { renderCatalog, setSchemaNodes } from './cluster-catalog.js';
import { state } from './state.js';

function renderStatus(data) {
  renderClusterSummary(data);
  renderPartitionOptions(data);
  renderNodes(data);
  renderRoutes(data);
  renderCatalog(data.metadata);
}

function renderModelOptions(data) {
  const select = $('#search-model');
  const selected = select.value;
  const models = data.models || { [data.model]: data.dimension };
  select.replaceChildren(...Object.entries(models).map(([model, dimension]) =>
    new Option(`${MODEL_NAMES[model] || model}（${dimension} 维）`, model)));
  const initial = data.resnet_enabled ? RESNET_MODEL : data.model;
  select.value = Object.hasOwn(models, selected) ? selected : initial;
}

function renderClusterSummary(data) {
  const online = data.nodes.filter((node) => node.online).length;
  $('#cluster-status').textContent = `${online} / ${data.nodes.length} 个节点在线`;
  $('#cluster-dot').classList.toggle('down', online !== data.nodes.length);
}

function renderDatasetOptions(names) {
  $$('.dataset-select').forEach((select) => {
    const selected = select.value;
    select.replaceChildren(new Option('全部数据集', ''), ...names.map((name) => new Option(name, name)));
    if (names.includes(selected)) select.value = selected;
  });
  $('#dataset-options').replaceChildren(...names.map((name) => new Option(name, name)));
}

function renderPartitionOptions(data) {
  $('#partition-field').hidden = data.strategy !== 'hybrid';
  const select = $('#partition-field select');
  const partitions = Math.min(data.nodes.length, 8);
  if (select.options.length !== partitions) {
    select.replaceChildren(...Array.from({ length: partitions },
      (_, index) => new Option(`${index + 1} 个节点`, String(index + 1))));
  }
}

function renderNodes(data) {
  const maximum = Math.max(1, ...data.nodes.map((node) => node.records || 0));
  $('#node-grid').innerHTML = data.nodes.map((node) => {
    const shards = data.shards.filter((shard) => shard.node === node.node).map((shard) => shardLabel(shard.id));
    const coverage = node.online ? `${node.indexed_by_model?.[data.model] ?? 0} / ${node.records}` : '—';
    return `<article class="panel node-card">
      <div class="section-heading"><h2>节点 ${node.node}</h2>
        <span class="node-state ${node.online ? '' : 'offline'}"><i class="dot"></i>${node.online ? '在线' : '离线'}</span>
      </div>
      <strong class="node-number">${pretty(node.records)}</strong><div class="subtle">图片记录</div>
      <progress max="${maximum}" value="${node.records || 0}" aria-label="节点 ${node.node} 图片记录"></progress>
      <dl>
        <div><dt>逻辑分片</dt><dd>${shards.join('、') || '—'}</dd></div>
        <div><dt>数据库</dt><dd>${esc(node.database || '—')}</dd></div>
        <div><dt>图片数据量</dt><dd>${node.online ? bytes(node.image_bytes) : '—'}</dd></div>
        <div><dt>默认向量覆盖</dt><dd>${coverage}</dd></div>
        ${data.resnet_enabled ? `<div><dt>ResNet 向量覆盖</dt><dd>${node.online ? `${node.indexed_by_model?.[RESNET_MODEL] ?? 0} / ${node.records}` : '—'}</dd></div>` : ''}
      </dl></article>`;
  }).join('');
}

function renderRoutes(data) {
  const total = Object.values(data.dataset_counts || {}).reduce((sum, count) => sum + count, 0);
  $('#route-note').textContent =
    `当前策略：${STRATEGY_NAMES[data.strategy]} · 特征维度 ${data.dimension} · 已统计 ${pretty(total)} 条记录`;

  const rows = Object.entries(data.datasets).map(([dataset, shards]) => {
    const writes = data.dataset_inventory?.[dataset]?.write_shards || [];
    const visited = data.strategy === 'hash'
      ? data.nodes.map((node) => node.node)
      : [...new Set(shards.map((shard) => shard.node))];
    const nodes = visited.sort((left, right) => left - right).map((node) => `节点 ${node}`).join('、');
    const count = data.dataset_counts?.[dataset] ?? 0;
    return `<tr><td>${esc(dataset)}</td><td>${writes.map(shardLabel).join('、') || '—'}</td>
      <td>${shards.map((shard) => shardLabel(shard.shard)).join('、') || '—'}</td>
      <td>${nodes || '—'}</td><td>${pretty(count)}</td></tr>`;
  });
  $('#routes').innerHTML = table(['数据集', '写入分片', '已登记查询分片', '按数据集查询时访问', '记录数'],
    rows, '导入图片后会显示分片路由。');
}

export async function refreshStatus() {
  try {
    const data = await api(state.isAdmin ? '/api/nodes' : '/api/library');
    const datasets = state.isAdmin ? Object.keys(data.datasets) : data.datasets;
    state.library = { models: data.models, model: data.model, dimension: data.dimension, datasets };
    renderModelOptions(data);
    renderDatasetOptions(datasets);
    if (state.isAdmin) {
      renderStatus(data);
      if (state.page === 'nodes') await setSchemaNodes(data.nodes);
    }
  } catch (error) {
    $('#cluster-status').textContent = '协调节点连接失败';
    $('#cluster-dot').classList.add('down');
    notice(error.message, true);
  }
}

/** Pick a few records for the "从图库选择查询图" strip. */
export async function refreshSamples() {
  try {
    const { records } = await api('/api/images?limit=100');
    const firstPerDataset = new Map();
    records.forEach((record) => {
      if (!firstPerDataset.has(record.dataset)) firstPerDataset.set(record.dataset, record);
    });
    const samples = [...firstPerDataset.values()];
    records.forEach((record) => {
      if (samples.length < 5 && !samples.includes(record)) samples.push(record);
    });
    $('#samples').innerHTML = samples.slice(0, 5).map((record) =>
      `<button type="button" class="sample" data-source="${esc(record.path)}" data-name="${esc(record.filename)}"
        aria-label="选择 ${esc(record.filename)}" title="${esc(record.filename)}" aria-pressed="${record.path === state.query}">
        <img src="${esc(record.thumbnail_path)}" alt=""></button>`).join('');
    $('#sample-section').hidden = samples.length === 0;
  } catch {
    $('#sample-section').hidden = true;
  }
}
