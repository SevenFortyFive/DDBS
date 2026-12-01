/** Browse table data and metadata in the coordinator and storage nodes. */

import { api } from './api.js';
import { $, bytes, esc, formStatus, pretty, table } from './dom.js';
import { shardLabel } from './labels.js';

const INDEX_ORIGINS = { c: '显式创建', pk: '主键', u: '唯一约束' };
let localTables = [];
let schemaRequest = 0;
let rowsRequest = 0;
let tablePage = null;

export function renderCatalog({ global_schemas, shards, nodes, uncertain_shards }) {
  const schemas = global_schemas.map((schema) => `<tr>
    <td><code>${esc(schema.relation_name)}</code></td>
    <td>${esc(schema.primary_key.join('、'))}</td>
    <td class="catalog-wrap">${esc(schema.columns.join('、'))}</td>
    <td class="catalog-wrap">${esc(schema.description)}</td>
  </tr>`);
  $('#global-schemas').innerHTML = table(['全局关系', '主键', '属性', '关系说明'], schemas, '暂无全局关系。');

  const inventories = new Map(nodes.filter((node) => node.online)
    .map((node) => [node.node, new Map(node.fragments.map((fragment) => [fragment.shard, fragment]))]));
  const uncertain = new Set(uncertain_shards);
  const rows = shards.map(({ id, node_id }) => {
    const inventory = inventories.get(node_id);
    const fragment = inventory?.get(id);
    return `<tr><th scope="row"><span class="chip shard">${shardLabel(id)}</span>
      ${uncertain.has(id) ? '<span class="subtle">路由待核对</span>' : ''}</th>
      <td><span class="chip node">节点 ${pretty(node_id)}</span></td>
      <td>${inventory ? pretty(fragment?.records ?? 0) : '—'}</td>
      <td>${inventory ? bytes(fragment?.image_bytes ?? 0) : '—'}</td></tr>`;
  });
  $('#fragment-allocations').innerHTML =
    table(['逻辑分片', '存储节点', '图片数', '原图大小'], rows, '暂无已分配的逻辑分片。');
}

export function setSchemaNodes(nodes) {
  const select = $('#schema-node');
  const selected = select.value;
  const options = nodes.map(({ node, site, online }) =>
    new Option(`节点 ${node} · 站点 ${site}${online ? '' : '（离线）'}`, node));
  select.replaceChildren(...options, new Option('协调节点 · 目录库', 'catalog'));
  const firstOnline = nodes.find(({ online }) => online);
  select.value = [...select.options].some((option) => option.value === selected)
    ? selected : String(firstOnline?.node ?? 'catalog');
  select.disabled = false;
  return refreshNodeSchema();
}

function databasePath(node) {
  return node === 'catalog' ? '/api/catalog' : `/api/nodes/${node}`;
}

export async function refreshNodeSchema() {
  const node = $('#schema-node').value;
  const select = $('#schema-table');
  const relation = select.value;
  const status = $('#schema-status');
  const request = ++schemaRequest;
  rowsRequest += 1;
  select.disabled = true;
  $('#schema-relations').hidden = true;
  const label = node === 'catalog' ? '协调节点' : `节点 ${node}`;
  formStatus(status, node ? `正在读取${label}的关系定义…` : '');
  if (!node) return;

  try {
    const schema = await api(`${databasePath(node)}/schema`);
    if (request !== schemaRequest) return;
    localTables = schema.tables;
    select.replaceChildren(...localTables.map(({ name }) => new Option(name, name)));
    if (localTables.some(({ name }) => name === relation)) select.value = relation;
    else if (localTables.some(({ name }) => name === 'images')) select.value = 'images';
    select.disabled = localTables.length === 0;
    formStatus(status, `${label} · ${schema.database} · ${localTables.length} 张表`);
    const headers = ['数据库文件', '模式版本', 'SQLite 版本', '日志模式', '页大小'];
    if (node !== 'catalog') headers.push('向量存储');
    $('#schema-settings').innerHTML = table(headers, [
      `<tr><td><code>${esc(schema.database)}</code></td><td>${pretty(schema.schema_version)}</td>
        <td>${esc(schema.sqlite_version)}</td><td>${esc(schema.journal_mode.toUpperCase())}</td>
        <td>${bytes(schema.page_size)}</td>${node === 'catalog' ? '' : '<td>小端 float32 BLOB</td>'}</tr>`,
    ]);
    return renderLocalRelation();
  } catch (error) {
    if (request !== schemaRequest) return;
    formStatus(status, error.message, true);
  }
}

export function renderLocalRelation() {
  const relation = localTables.find(({ name }) => name === $('#schema-table').value);
  $('#schema-relations').hidden = !relation;
  if (!relation) return;
  const columns = relation.columns.map((column) => `<tr>
    <td><code>${esc(column.name)}</code></td><td>${esc(column.type || '—')}</td>
    <td>${column.not_null ? '是' : '—'}</td><td>${column.pk || '—'}</td>
    <td><code>${esc(column.default_value ?? '—')}</code></td></tr>`);
  $('#schema-columns').innerHTML = table(['字段', '声明类型', '声明 NOT NULL', '主键顺序', '默认值'], columns, '暂无字段。');

  const foreignKeys = relation.foreign_keys.map((key) => `<tr>
    <td>${key.id + 1}</td><td><code>${esc(key.source)}</code></td>
    <td><code>${esc(key.target_table)}.${esc(key.target_column ?? '主键')}</code></td>
    <td>${esc(key.on_update)}</td><td>${esc(key.on_delete)}</td></tr>`);
  $('#schema-foreign-keys').innerHTML = table(['外键组', '本地字段', '引用字段', '更新规则', '删除规则'], foreignKeys, '当前关系没有外键。');

  const indexes = relation.indexes.map((index) => {
    const keys = index.keys.map((key) => `${key.name ?? '表达式'} ${key.descending ? 'DESC' : 'ASC'} (${key.collation})`);
    return `<tr><td><code>${esc(index.name)}</code></td><td>${esc(INDEX_ORIGINS[index.origin] ?? index.origin)}</td>
      <td>${index.unique ? '是' : '否'}</td><td>${index.partial ? '是' : '否'}</td>
      <td class="catalog-wrap"><code>${esc(keys.join('、'))}</code></td></tr>`;
  });
  $('#schema-indexes').innerHTML = table(['索引', '来源', '唯一索引', '部分索引', '键顺序与排序规则'], indexes, '当前关系没有独立索引。');
  tablePage = null;
  return refreshTableRows();
}

function renderCell(value, column, imageId) {
  if (value === null) return '<span class="subtle">NULL</span>';
  if (value === '') return '<span class="subtle">空字符串</span>';
  if (typeof value !== 'object') return `<span class="table-cell-text">${esc(value)}</span>`;
  if (value.truncated) return `<span class="table-cell-text">${esc(value.text)}…</span>`;

  const size = `<span class="chip">BLOB · ${bytes(value.bytes)}</span>`;
  if (value.sample) {
    const preview = value.sample.map((number) => number === null ? '—' : Number(number.toPrecision(4))).join(', ');
    return `${size}<span class="table-data-note">前 ${value.sample.length} 项 [${esc(preview)}]</span>`;
  }
  if (imageId && (column === 'content' || column === 'thumbnail')) {
    const path = `/api/images/${encodeURIComponent(imageId)}/${column}`;
    return `${size}<a class="table-data-note" href="${esc(path)}" target="_blank" rel="noopener">
      ${column === 'content' ? '打开原图' : '打开缩略图'}</a>`;
  }
  return size;
}

async function refreshTableRows(offset = 0) {
  const node = $('#schema-node').value;
  const name = $('#schema-table').value;
  const status = $('#schema-rows-status');
  const content = $('#schema-rows');
  const pager = $('#schema-rows-pagination');
  const refresh = $('#refresh-table-rows');
  const request = ++rowsRequest;
  refresh.disabled = true;
  content.hidden = pager.hidden = true;
  formStatus(status, `正在读取 ${name}…`);
  const params = new URLSearchParams({ table: name, offset });
  try {
    const page = await api(`${databasePath(node)}/rows?${params}`);
    if (request !== rowsRequest) return;
    tablePage = page;
    const imageIndex = name === 'image_files' ? page.columns.indexOf('image_id') : -1;
    const records = page.rows.map((row) => `<tr>${row.map((value, i) =>
      `<td>${renderCell(value, page.columns[i], row[imageIndex])}</td>`).join('')}</tr>`);
    content.innerHTML = table(page.columns, records, '这张表暂无记录。');
    content.hidden = false;
    formStatus(status, `${name} · 共 ${pretty(page.total)} 行`);
    if (page.total > page.limit) {
      $('#schema-rows-page').textContent = `第 ${pretty(page.offset + 1)}–${pretty(page.offset + page.rows.length)} 行`;
      $('#previous-table-rows').disabled = page.offset === 0;
      $('#next-table-rows').disabled = page.offset + page.rows.length >= page.total;
      pager.hidden = false;
    }
  } catch (error) {
    if (request === rowsRequest) formStatus(status, error.message, true);
  } finally {
    if (request === rowsRequest) refresh.disabled = false;
  }
}

export function changeTablePage(direction) {
  const offset = tablePage ? Math.max(0, tablePage.offset + direction * tablePage.limit) : 0;
  return refreshTableRows(offset);
}
