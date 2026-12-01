/** Render the global catalog and the selected node's SQLite schema. */

import { api } from './api.js';
import { $, bytes, esc, formStatus, pretty, table } from './dom.js';
import { STRATEGY_NAMES, shardLabel } from './labels.js';

const STATUS = { unknown: '待检查', online: '在线', offline: '离线' };
const INDEX_ORIGINS = { c: '显式创建', pk: '主键', u: '唯一约束' };
let localTables = [];
let schemaRequest = 0;

function renderSchema(metadata) {
  const schemas = metadata.global_schemas.map((schema) => `<tr>
    <td><code>${esc(schema.relation_name)}</code></td>
    <td>${esc(schema.primary_key.join('、'))}</td>
    <td class="catalog-wrap">${esc(schema.columns.join('、'))}</td>
    <td class="catalog-wrap">${esc(schema.description)}</td>
  </tr>`);
  $('#global-schemas').innerHTML = table(['全局关系', '主键', '属性', '关系说明'], schemas, '暂无全局关系。');

  const rules = metadata.fragmentation_rules.map((rule) => `<tr>
    <td>${esc(STRATEGY_NAMES[rule.strategy])}${rule.active ? '（当前）' : ''}</td>
    <td><code>${esc(rule.relation_name)}</code></td>
    <td>${esc(rule.fragment_type)}</td>
    <td>${esc(rule.keys.join('、'))}</td>
    <td class="catalog-wrap">${esc(rule.rule)}</td>
  </tr>`);
  $('#fragmentation-rules').innerHTML = table(['策略', '根关系', '分片类型', '分片键', '规则'], rules, '暂无分片规则。');
}

function renderAllocations(metadata) {
  const allocations = new Map(metadata.fragment_allocations.map((row) => [row.fragment_id, row.node_id]));
  const nodes = new Map(metadata.database_nodes.map((node) => [node.id, node]));
  const rows = metadata.fragments.map((fragment) => {
    const node = nodes.get(allocations.get(fragment.id));
    return `<tr><td>${shardLabel(fragment.id)}</td><td>${esc(STRATEGY_NAMES[fragment.strategy])}</td>
      <td>${node ? `节点 ${node.id}` : '—'}</td>
      <td>${esc(STATUS[node?.status] || '—')}</td></tr>`;
  });
  $('#fragment-allocations').innerHTML = table(['逻辑分片', '分片策略', '分配节点', '节点状态'],
    rows, '导入图片后会显示已分配的逻辑分片。');
}

export function renderCatalog(metadata) {
  renderSchema(metadata);
  renderAllocations(metadata);
}

export function setSchemaNodes(nodes) {
  const select = $('#schema-node');
  const selected = select.value;
  select.replaceChildren(...nodes.map(({ node, site, online }) =>
    new Option(`节点 ${node} · 站点 ${site}${online ? '' : '（离线）'}`, node)));
  const firstOnline = nodes.find(({ online }) => online);
  select.value = nodes.some(({ node }) => String(node) === selected)
    ? selected : String(firstOnline?.node ?? nodes[0]?.node ?? '');
  select.disabled = nodes.length === 0;
  return refreshNodeSchema();
}

export async function refreshNodeSchema() {
  const node = $('#schema-node').value;
  const select = $('#schema-table');
  const relation = select.value;
  const status = $('#schema-status');
  const request = ++schemaRequest;
  select.disabled = true;
  $('#schema-relations').hidden = true;
  formStatus(status, node ? `正在读取节点 ${node} 的关系定义…` : '暂无已登记存储节点。');
  if (!node) return;

  try {
    const schema = await api(`/api/nodes/${node}/schema`);
    if (request !== schemaRequest) return;
    localTables = schema.tables;
    select.replaceChildren(...localTables.map(({ name }) => new Option(name, name)));
    if (localTables.some(({ name }) => name === relation)) select.value = relation;
    else if (localTables.some(({ name }) => name === 'images')) select.value = 'images';
    select.disabled = localTables.length === 0;
    formStatus(status, `节点 ${node} · ${localTables.length} 张表`);
    $('#schema-settings').innerHTML = table(['数据库文件', '模式版本', 'SQLite 版本', '日志模式', '页大小', '向量存储'], [
      `<tr><td><code>${esc(schema.database)}</code></td><td>${pretty(schema.schema_version)}</td>
        <td>${esc(schema.sqlite_version)}</td><td>${esc(schema.journal_mode.toUpperCase())}</td>
        <td>${bytes(schema.page_size)}</td><td>小端 float32 BLOB</td></tr>`,
    ]);
    renderLocalRelation();
  } catch (error) {
    if (request !== schemaRequest) return;
    formStatus(status, error.message, true);
  }
}

export function renderLocalRelation() {
  const relation = localTables.find(({ name }) => name === $('#schema-table').value);
  $('#schema-relations').hidden = !relation;
  const columns = (relation?.columns ?? []).map((column) => `<tr>
    <td><code>${esc(column.name)}</code></td><td>${esc(column.type || '—')}</td>
    <td>${column.not_null ? '是' : '—'}</td><td>${column.pk || '—'}</td>
    <td><code>${esc(column.default_value ?? '—')}</code></td></tr>`);
  $('#schema-columns').innerHTML = table(['字段', '声明类型', '声明 NOT NULL', '主键顺序', '默认值'], columns, '暂无字段。');

  const foreignKeys = (relation?.foreign_keys ?? []).map((key) => `<tr>
    <td>${key.id + 1}</td><td><code>${esc(key.source)}</code></td>
    <td><code>${esc(key.target_table)}.${esc(key.target_column ?? '主键')}</code></td>
    <td>${esc(key.on_update)}</td><td>${esc(key.on_delete)}</td></tr>`);
  $('#schema-foreign-keys').innerHTML = table(['外键组', '本地字段', '引用字段', '更新规则', '删除规则'], foreignKeys, '当前关系没有外键。');

  const indexes = (relation?.indexes ?? []).map((index) => {
    const keys = index.keys.map((key) => `${key.name ?? '表达式'} ${key.descending ? 'DESC' : 'ASC'} (${key.collation})`);
    return `<tr><td><code>${esc(index.name)}</code></td><td>${esc(INDEX_ORIGINS[index.origin] ?? index.origin)}</td>
      <td>${index.unique ? '是' : '否'}</td><td>${index.partial ? '是' : '否'}</td>
      <td class="catalog-wrap"><code>${esc(keys.join('、'))}</code></td></tr>`;
  });
  $('#schema-indexes').innerHTML = table(['索引', '来源', '唯一索引', '部分索引', '键顺序与排序规则'], indexes, '当前关系没有独立索引。');
}
