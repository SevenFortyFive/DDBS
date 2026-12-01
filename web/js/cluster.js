/**
 * Library options, node availability and dataset routes.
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
  if (state.page === 'nodes') {
    renderNodes(data);
    renderRoutes(data);
    renderCatalog(data);
    return setSchemaNodes(data.nodes);
  }
}

function renderNodes(data) {
  const [low, high] = data.site_delay_ms;
  const delay = high ? `跨站模拟延迟 ${low}–${high} ms` : '无跨站模拟延迟';
  $('#site-topology').textContent = `协调节点位于站点 ${data.coordinator_site} · ${delay}`;
  const rows = data.nodes.map(({ node, site, online, error, records, image_bytes, database_bytes }) =>
    `<tr><th scope="row">节点 ${pretty(node)}</th><td>${pretty(site)}</td>
      <td title="${esc(error)}">${online ? '在线' : '离线'}</td>
      <td>${pretty(records)}</td><td>${bytes(image_bytes)}</td><td>${bytes(database_bytes)}</td></tr>`);
  $('#node-volume').innerHTML = table(['存储节点', '站点', '状态', '图片数', '原图大小', '数据库大小'],
    rows, '暂无已登记存储节点。');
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
  const { keys, rule } = data.fragmentation_rule;
  $('#fragmentation-rule').textContent = `${STRATEGY_NAMES[data.strategy]}（${keys.join('、')}）。${rule}`;
  const owners = new Map(data.shards.map(({ id, node_id }) => [id, node_id]));
  const rows = Object.entries(data.datasets).map(([dataset, { write_shards, query_shards }]) => {
    const visited = [...new Set(query_shards.map((shard) => owners.get(shard)))].sort((left, right) => left - right);
    const nodes = visited.map((node) => `节点 ${node}`).join('、');
    return `<tr><th scope="row">${esc(dataset)}</th><td>${write_shards.map(shardLabel).join('、') || '—'}</td>
      <td>${query_shards.map(shardLabel).join('、') || '—'}</td><td>${nodes || '—'}</td></tr>`;
  });
  $('#routes').innerHTML = table(['数据集', '写入分片', '查询分片', '查询节点'], rows, '导入图片后会显示分片路由。');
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
