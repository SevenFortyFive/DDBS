/**
 * Library options, node availability and dataset routes.
 *
 * Ordinary users load library metadata; administrators also load diagnostics.
 */

import { api } from './api.js';
import { $, $$, esc, notice, table } from './dom.js';
import { MODEL_NAMES, RESNET_MODEL, shardLabel } from './labels.js';
import { renderCatalog, setSchemaNodes } from './cluster-catalog.js';
import { state } from './state.js';

function renderStatus(data) {
  renderClusterSummary(data);
  renderPartitionOptions(data);
  if (state.page === 'nodes') {
    renderSites(data);
    renderRoutes(data);
    renderCatalog(data.metadata);
    return setSchemaNodes(data.nodes);
  }
}

function renderSites(data) {
  const sites = new Map([[data.coordinator_site, ['协调节点']]]);
  for (const { node, site } of data.nodes) {
    if (!sites.has(site)) sites.set(site, []);
    sites.get(site).push(`节点 ${node}`);
  }
  const topology = [...sites].sort(([left], [right]) => left - right)
    .map(([site, members]) => `站点 ${site}（${members.join('、')}）`);
  const [low, high] = data.site_delay_ms;
  const delay = high ? `跨站模拟延迟 ${low}–${high} ms` : '跨站模拟延迟已关闭';
  $('#site-topology').textContent = [...topology, delay].join(' · ');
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

function renderRoutes(data) {
  const sites = new Map(data.nodes.map(({ node, site }) => [node, site]));
  const rows = Object.entries(data.datasets).map(([dataset, shards]) => {
    const writes = data.dataset_inventory?.[dataset]?.write_shards || [];
    const visited = data.strategy === 'hash'
      ? data.nodes.map((node) => node.node)
      : [...new Set(shards.map((shard) => shard.node))];
    const nodes = visited.sort((left, right) => left - right).map((node) => `节点 ${node}`).join('、');
    const targetSites = [...new Set(visited.map((node) => sites.get(node)))].sort((a, b) => a - b);
    return `<tr><td>${esc(dataset)}</td><td>${writes.map(shardLabel).join('、') || '—'}</td>
      <td>${shards.map((shard) => shardLabel(shard.shard)).join('、') || '—'}</td>
      <td>${nodes || '—'}</td><td>${targetSites.join('、') || '—'}</td></tr>`;
  });
  $('#routes').innerHTML = table(['数据集', '写入分片', '已登记查询分片', '查询节点', '查询站点编号'],
    rows, '导入图片后会显示分片路由。');
}

export async function refreshStatus() {
  try {
    const data = await api(state.isAdmin ? '/api/nodes' : '/api/library');
    const datasets = state.isAdmin ? Object.keys(data.datasets) : data.datasets;
    state.library = { models: data.models, model: data.model, dimension: data.dimension, datasets };
    renderModelOptions(data);
    renderDatasetOptions(datasets);
    if (state.isAdmin) await renderStatus(data);
  } catch (error) {
    $('#cluster-status').textContent = '协调节点连接失败';
    $('#cluster-dot').classList.add('down');
    notice(error.message, true);
  }
}

/** Pick a few records for the "从图库选择查询图" strip. */
export async function refreshSamples() {
  try {
    const { records } = await api('/api/images?limit=100&projection=card');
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
