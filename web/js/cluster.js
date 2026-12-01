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
    renderTopology(data);
    renderRoutes(data);
    renderCatalog(data);
    return setSchemaNodes(data.nodes);
  }
}

function renderClusterSummary(data) {
  const online = data.nodes.filter((node) => node.online).length;
  $('#cluster-status').textContent = `${online}/${data.nodes.length} 节点在线`;
  $('#cluster-detail').textContent =
    `${data.shards.length} 个分片 · ${Object.keys(data.datasets).length} 个数据集`;
  $('#cluster-dot').classList.toggle('down', online !== data.nodes.length);
}

function renderNodes(data) {
  const maxDatabase = Math.max(...data.nodes.map(({ database_bytes: size }) => size || 0), 1);
  $('#node-volume').innerHTML = data.nodes.map(({ node, site, online, error, records, image_bytes, database_bytes }) => {
    const share = online ? Math.max(4, Math.round(((database_bytes || 0) / maxDatabase) * 100)) : 0;
    return `<article class="node-card${online ? '' : ' offline'}">
      <div class="node-head">
        <div class="node-title"><strong>节点 ${pretty(node)}</strong><span class="node-site">站点 ${pretty(site)}</span></div>
        <span class="status-pill${online ? '' : ' offline'}">${online ? '在线' : '离线'}</span>
      </div>
      <div class="node-primary"><strong>${online ? pretty(records) : '—'}</strong><small>张图片</small></div>
      <div class="node-stats">
        <div><span>原图大小</span><strong>${online ? bytes(image_bytes) : '—'}</strong></div>
        <div><span>数据库大小</span><strong>${online ? bytes(database_bytes) : '—'}</strong></div>
      </div>
      <div>
        <div class="node-bar" aria-hidden="true"><span style="width:${share}%"></span></div>
        <div class="node-bar-label"><span>相对存储占用</span><span>${share}%</span></div>
      </div>
      ${error ? `<p class="node-error" title="${esc(error)}">${esc(error)}</p>` : ''}
    </article>`;
  }).join('') || '<p class="subtle">暂无已登记存储节点。</p>';
  $('#nodes-updated').textContent = `更新于 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`;
}

function renderTopology(data) {
  const [low, high] = data.site_delay_ms;
  const delay = high ? `跨站模拟延迟 ${low}–${high} ms` : '无跨站模拟延迟';
  $('#site-topology').textContent = `协调节点位于站点 ${data.coordinator_site} · ${delay}`;

  const sites = new Map();
  data.nodes.forEach((node) => {
    if (!sites.has(node.site)) sites.set(node.site, []);
    sites.get(node.site).push(node);
  });
  const siteMarkup = [...sites.entries()]
    .sort(([left], [right]) => left - right)
    .map(([site, nodes]) => `<div class="topo-site"><span>站点 ${site}</span>
      <div class="topo-nodes">${nodes.map(({ node, online }) => `
        <span class="topo-node${online ? '' : ' offline'}"><span class="dot${online ? '' : ' down'}"></span>节点 ${node}</span>`).join('')}
      </div></div>`).join('');

  $('#topology').innerHTML = siteMarkup
    ? `<div class="topo-coordinator"><span>协调节点</span><strong>站点 ${data.coordinator_site}</strong><small>:${esc(location.port || '80')}</small></div>
       <span class="topo-link" aria-hidden="true"></span>
       <div class="topo-sites">${siteMarkup}</div>`
    : '';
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
  const shards = (list) => (list.length
    ? list.map((shard) => `<span class="chip shard">${shardLabel(shard)}</span>`).join('')
    : '—');
  const rows = Object.entries(data.datasets).map(([dataset, { write_shards, query_shards }]) => {
    const visited = [...new Set(query_shards.map((shard) => owners.get(shard)))].sort((left, right) => left - right);
    const nodes = visited.map((node) => `<span class="chip node">节点 ${node}</span>`).join(' ') || '—';
    return `<tr><th scope="row">${esc(dataset)}</th><td>${shards(write_shards)}</td>
      <td>${shards(query_shards)}</td><td>${nodes}</td></tr>`;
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
    if (state.isAdmin) {
      await renderStatus(data);
    } else {
      $('#cluster-status').textContent = '协调节点已连接';
      $('#cluster-detail').textContent =
        `${datasets.length} 个数据集 · ${Object.keys(data.models || {}).length} 种向量`;
      $('#cluster-dot').classList.remove('down');
    }
  } catch (error) {
    $('#cluster-status').textContent = '协调节点连接失败';
    $('#cluster-detail').textContent = '请检查集群启动窗口';
    $('#cluster-dot').classList.add('down');
    notice(error.message, true);
  }
}

/** Pick a few records for the "图库快速选择" strip. */
export async function refreshSamples() {
  try {
    const { records, total } = await api('/api/images?limit=100&projection=card');
    state.total = total;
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
    $('#sample-section').hidden = samples.length === 0 || Boolean(state.query);
  } catch {
    $('#sample-section').hidden = true;
  }
}
