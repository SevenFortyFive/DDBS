/**
 * The classroom demo script: nine chapters that walk from "find a similar
 * photo" through import, point query, shard catalogue, node verification,
 * browsing, editing, deletion, distributed search, and the query-plan
 * comparison.
 *
 * Each chapter owns a slice of `CHAPTER_SECONDS`; actions are paced with
 * `beat()`, which waits on the chapter clock, so a fast machine never rushes
 * the narration. Denser steps get more seconds.
 */

export const CHAPTER_SECONDS = [12, 16, 12, 14, 11, 10, 18, 10, 15];

const DEMO_DATASET = '课堂演示';
const DEMO_CATEGORY = '花卉';
const DEMO_EDITED_CATEGORY = '课堂花卉';
const QUERY_PHOTO = '/demo/photos/flowers-query.jpg';

/** Details captured on the way, reused by the node-verification chapters. */
const found = { id: '', node: '1', shard: '1' };

/** Remove records left behind by an interrupted rehearsal. */
async function resetDemoDataset() {
  try {
    const response = await fetch(`/api/images?dataset=${encodeURIComponent(DEMO_DATASET)}&limit=100&projection=card`);
    if (!response.ok) return;
    const { records = [] } = await response.json();
    for (const record of records) {
      await fetch(`/api/images/${encodeURIComponent(record.id)}`, { method: 'DELETE' });
    }
  } catch {
    /* the rehearsal can still run without cleanup */
  }
}

/** Read the storage address shown in the record dialog. */
function storageAddress(t) {
  return t.all('#record-dialog dt').find((term) => term.textContent === '存储位置')?.nextElementSibling;
}

function readAddress(address) {
  const match = address?.textContent.match(/节点\s*(\d+)\s*·\s*s(\d+)/);
  if (!match) return;
  found.node = match[1];
  found.shard = match[2];
}

/** Open the records page with one dataset selected. */
async function filterByDataset(t, dataset) {
  await t.point(t.one('nav [data-page=records]'), { click: true, settle: 320 });
  await t.until(() => !t.one('#page-records').hidden, '未能进入图片管理');
  const form = t.one('#filter-form');
  await t.choose(form.elements.dataset, dataset);
  await t.point(t.one('#filter-form button[type=submit]'), { click: true, settle: 300 });
  await t.until(() => !t.one('#records-content').hasAttribute('aria-busy'), '图库列表未加载');
}

async function chapterSearch(t) {
  await t.chapter(1, '以图搜图');
  await t.point(t.one('#case-grid .case-card[data-source$="/flowers-query.jpg"]'), { click: true });
  await t.until(() => !t.one('#query-preview').hidden, '查询图没有载入');
  t.caption('先选一张实拍照片作为查询图，系统提取它的特征向量。');
  await t.beat(4);

  const form = t.one('#search-form');
  await t.point(form.elements.k);
  form.elements.k.value = '5';
  t.caption('限定数据集与 Top-5，再提交检索。');
  await t.beat(7);

  await t.point(form.querySelector('[type=submit]'), { click: true });
  await t.until(() => t.one('#results [data-record]'), '检索没有返回结果');
  t.caption('返回五张相似照片，按余弦相似度从高到低排列。');
  await t.beat(10);
  await t.point(t.one('#results .match'));
  await t.beat(13);
}

async function chapterImport(t) {
  await t.chapter(2, '导入图片');
  await t.point(t.one('.header-actions [data-import]'), { click: true });
  await t.until(() => t.one('#import-dialog').open, '导入对话框没有打开');
  const form = t.one('#import-form');

  await t.point(form.elements.dataset);
  await t.fill(form.elements.dataset, DEMO_DATASET);
  await t.point(form.elements.category);
  await t.fill(form.elements.category, DEMO_CATEGORY);
  t.caption('数据集决定写进哪些分片，类别是节点内的筛选字段。');
  await t.beat(6.5);

  await t.attach(form.elements.files, QUERY_PHOTO, 'sunflower.jpg');
  await t.point(t.one('#import-file-summary'));
  t.caption('原图、拍摄信息与向量，在一个本地事务里写入属主节点。');
  await t.beat(11);

  await t.point(form.querySelector('button[type=submit]'), { click: true });
  await t.until(() => /新增 1 张/.test(t.one('#import-report').textContent), '导入没有完成');
  t.caption('报告显示新增 1 张，图片编号里带着分片号。');
  await t.beat(16);
}

async function chapterPointQuery(t) {
  await t.chapter(3, '按编号点查');
  await t.point(t.one('#import-dialog [data-close]'), { click: true, settle: 220 });
  t.caption('这张照片落在哪个数据集、哪个分片？按编号查一次。');
  await filterByDataset(t, DEMO_DATASET);
  await t.until(() => t.one('#records-content [data-record]'), '演示数据集为空');
  await t.beat(4.5);

  await t.point(t.one('#records-content [data-record]'), { click: true });
  await t.until(() => t.one('#record-dialog[open] .record-id .selectable'), '图片详情没有打开');
  found.id = t.one('#record-dialog .record-id .selectable').textContent.trim();
  t.caption('详情给出全局图片编号，前缀就是分片号。');
  await t.beat(7.5);
  await t.point(t.one('#record-dialog .record-id'));

  const address = storageAddress(t);
  readAddress(address);
  t.caption('管理员还能看到它落在哪个节点、哪个分片。');
  await t.beat(10);
  await t.point(address);
  await t.beat(12);
}

async function chapterCatalog(t) {
  await t.chapter(4, '分片目录');
  await t.point(t.one('#record-dialog [data-close]'), { click: true, settle: 220 });
  t.caption('协调端保存分片目录，三个存储节点各自保存图片。');
  await t.point(t.one('nav [data-page=nodes]'), { click: true, settle: 320 });
  await t.until(() => !t.one('#page-nodes').hidden && !t.one('#schema-node').disabled, '数据库设计页没有就绪');
  await t.beat(5);

  await t.point(t.one('#node-volume'));
  await t.beat(7.5);

  const nodeSelect = t.one('#schema-node');
  const tableSelect = t.one('#schema-table');
  await t.point(nodeSelect, { settle: 320 });
  await t.choose(nodeSelect, 'catalog');
  await t.until(() => [...tableSelect.options].some((option) => option.value === 'fragments'), '目录表没有加载');
  await t.choose(tableSelect, 'fragments');
  await t.until(() => t.one('#schema-rows tbody tr'), '目录行没有加载');
  t.caption('目录库登记每个分片的唯一属主。');
  await t.beat(11);

  const row = t.all('#schema-rows tbody tr').find((item) =>
    Number(item.cells[0]?.textContent.trim()) === Number(found.shard)
    && item.cells[1]?.textContent.trim() === found.node);
  if (row) await t.point(row.cells[1]);
  t.caption(`分片 s${String(found.shard).padStart(2, '0')} 的属主是节点 ${found.node}。`);
  await t.beat(14);
}

async function chapterNodeTable(t) {
  await t.chapter(5, '节点表核对');
  const nodeSelect = t.one('#schema-node');
  const tableSelect = t.one('#schema-table');
  t.caption(`切到节点 ${found.node} 的图片表，按同一编号核对。`);
  await t.point(nodeSelect, { settle: 260 });
  await t.choose(nodeSelect, found.node);
  await t.until(() => [...tableSelect.options].some((option) => option.value === 'images'), '节点表没有加载');
  await t.choose(tableSelect, 'images');
  await t.until(() => t.one('#schema-rows tbody tr'), '节点表行没有加载');
  await t.beat(4.5);

  const findRow = () => t.all('#schema-rows tbody tr').find((item) =>
    [...item.cells].some((cell) => cell.textContent.includes(found.id)));
  let row = findRow();
  const next = t.one('#next-table-rows');
  for (let page = 0; !row && page < 3 && next && !next.disabled; page += 1) {
    const label = t.one('#schema-rows-page').textContent;
    await t.point(next, { click: true, settle: 240 });
    await t.until(() => t.one('#schema-rows-page').textContent !== label && !t.one('#schema-rows').hidden, '节点表翻页超时');
    await t.sleep(700);
    row = findRow();
  }
  if (!row) throw new Error('节点表中没有找到这张图片');

  const cell = [...row.cells].find((item) => item.textContent.trim() === found.id);
  await t.point(cell || row);
  t.caption('编号、分片与节点都对得上，说明记录确实存在这里。');
  await t.beat(11);
}

async function chapterBrowse(t) {
  await t.chapter(6, '条件浏览与翻页');
  t.caption('按数据集筛选时，协调端只访问覆盖它的分片。');
  await filterByDataset(t, 'Flowers');
  t.caption('Flowers 只落在一个节点，这次浏览只访问 1 个节点。');
  await t.beat(5);

  const form = t.one('#filter-form');
  await t.choose(form.elements.dataset, '实拍案例');
  await t.point(t.one('#filter-form button[type=submit]'), { click: true, settle: 300 });
  await t.until(() => !t.one('#records-content').hasAttribute('aria-busy'), '图库列表未加载');
  t.caption('换成实拍案例的 132 张照片，每页十条。');
  await t.beat(7.5);

  await t.point(t.one('#next-page'), { click: true, settle: 260 });
  await t.until(() => t.one('#page-info').textContent.includes('第 2 页'), '翻页没有完成');
  t.caption('翻页用编号游标，新导入的记录不会挤动当前页。');
  await t.beat(10);
}

async function chapterMaintain(t) {
  await t.chapter(7, '修改与删除');
  t.caption('回到刚导入的照片，改一下它的类别。');
  await filterByDataset(t, DEMO_DATASET);
  await t.until(() => t.one('#records-content [data-record]'), '演示数据集为空');
  await t.point(t.one('#records-content [data-record]'), { click: true });
  await t.until(() => t.one('#edit-form'), '编辑表单没有加载');

  const category = t.one('#edit-form input[name=category]');
  await t.point(category);
  await t.fill(category, DEMO_EDITED_CATEGORY);
  t.caption('把类别改成「课堂花卉」，修改只写回这个节点。');
  await t.beat(6);

  await t.point(t.one('#edit-form button[type=submit]'), { click: true, settle: 260 });
  await t.until(() => !t.one('#record-dialog').open, '保存没有完成');
  await t.until(() => t.one('#records-content [data-record]'), '图库没有刷新');
  t.caption('再打开这张图，修订记录里多了一条编辑。');
  await t.beat(9.5);

  await t.point(t.one('#records-content [data-record]'), { click: true });
  await t.until(() => t.one('#edit-form'), '编辑表单没有加载');
  const history = t.one('#record-dialog details.revision-history');
  if (history) await t.point(history.querySelector('summary'));
  await t.beat(13);

  t.caption('删除会把文件、拍摄信息和向量一起清掉。');
  await t.beat(15);
  await t.point(t.one('#delete-record'), { click: true });
  await t.until(() => t.one('#confirm-dialog[open]'), '确认框没有出现');
  await t.point(t.one('#confirm-ok'), { click: true, settle: 220 });
  await t.until(() => !t.one('#record-dialog').open, '删除没有完成');
  t.caption('删除后，这个数据集里不再有记录。');
  await t.beat(18);
}

async function chapterDistributed(t) {
  await t.chapter(8, '跨节点检索');
  await t.point(t.one('nav [data-page=search]'), { click: true, settle: 300 });
  await t.until(() => !t.one('#page-search').hidden, '检索页没有就绪');
  const form = t.one('#search-form');
  await t.choose(form.elements.dataset, '实拍案例');
  form.elements.compare.checked = false;
  await t.point(form.querySelector('[type=submit]'), { click: true });
  await t.until(() => !t.one('#results').hasAttribute('aria-busy') && t.one('#results [data-record]'), '检索没有返回结果');
  t.caption('三个节点各自筛选评分，只回传本地前五名。');
  await t.beat(4.5);

  await t.point(t.one('#trace-summary'));
  t.caption('协调端合并成全局前五，排序与单库一致。');
  await t.beat(7);
  await t.point(t.one('#results .match'));
  await t.beat(10);
}

async function chapterPlans(t) {
  await t.chapter(9, '查询优化对照');
  const form = t.one('#search-form');
  await t.choose(form.elements.dataset, 'Flowers');
  form.elements.compare.checked = true;
  await t.point(form.querySelector('[type=submit]'), { click: true });
  await t.until(() => t.all('#comparison-cards .plan-card').length === 3, '没有生成三种查询计划');
  t.caption('同一查询跑三种计划：广播、水平裁剪，再加垂直投影。');
  await t.beat(4.5);

  let cards = t.all('#comparison-cards .plan-card');
  await t.point(cards[1].querySelector('.plan-metrics > div'));
  t.caption('Flowers 只覆盖一个节点：广播访问三个，裁剪后只剩一个。');
  await t.beat(8);

  await t.choose(form.elements.dataset, '实拍案例');
  const previous = t.one('#result-count').textContent;
  await t.point(form.querySelector('[type=submit]'), { click: true });
  await t.until(() => {
    const count = t.one('#result-count').textContent;
    return count.includes('返回') && count !== previous
      && t.all('#comparison-cards .plan-card').length === 3;
  }, '没有生成实拍案例的三种查询计划');
  await t.sleep(600);
  cards = t.all('#comparison-cards .plan-card');
  t.caption('三个节点都有候选时，投影把回传量降下来，排名与分数一致。');
  await t.point(cards[2].querySelectorAll('.plan-metrics > div')[2]);
  await t.beat(15);
}

export async function runClassroomDemo(t) {
  await resetDemoDataset();
  await chapterSearch(t);
  await chapterImport(t);
  await chapterPointQuery(t);
  await chapterCatalog(t);
  await chapterNodeTable(t);
  await chapterBrowse(t);
  await chapterMaintain(t);
  await chapterDistributed(t);
  await chapterPlans(t);
}
