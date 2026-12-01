/**
 * Application bootstrap: navigation, event wiring, and data refresh.
 *
 * Page modules export focused functions; this module is the only place that
 * knows about element ids shared across pages (dialogs, forms, nav links).
 */

import { api } from './api.js';
import { addCaptureFilters } from './capture.js';
import { changeTablePage, refreshNodeSchema, renderLocalRelation } from './cluster-catalog.js';
import { refreshSamples, refreshStatus } from './cluster.js';
import { $, $$, formStatus, hideNotice, notice, paramsOf } from './dom.js';
import { on } from './events.js';
import {
  importImages, importPhotoCases, importSynthetic, loadPhotoCases, selectPhotoCase, updateImportSummary,
} from './importer.js';
import { ADMIN_RECORDS_PAGE, PAGES, PAGE_EYEBROWS } from './labels.js';
import {
  applyFilters, clearFilters, nextPage, previousPage, renderRecords, removeFilter, resetRecords, showRecord,
} from './records.js';
import { clearQuery, search, setQueryMode, updateVectorHint, useQuery, useRecordQuery } from './search.js';
import { state } from './state.js';

async function refreshAll() {
  await refreshStatus();
  updateVectorHint();
}

function navigate() {
  const key = location.hash.slice(1);
  const allowed = state.isAdmin || key !== 'nodes';
  const page = allowed && Object.hasOwn(PAGES, key) ? key : 'search';
  if (!allowed) history.replaceState(null, '', '#search');
  if (state.page && state.page !== page) window.scrollTo(0, 0);
  state.page = page;

  Object.keys(PAGES).forEach((name) => { $(`#page-${name}`).hidden = name !== page; });
  $$('nav a').forEach((link) => {
    if (link.dataset.page === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  const adminRecords = state.isAdmin && page === 'records';
  const labels = adminRecords ? ADMIN_RECORDS_PAGE : PAGES[page];
  [$('#page-title').textContent, $('#page-description').textContent] = labels;
  $('#page-eyebrow').textContent = adminRecords ? PAGE_EYEBROWS.adminRecords : PAGE_EYEBROWS[page];
  document.title = `${labels[0]} · 图片向量库`;

  if (page === 'records') renderRecords();
  if (page === 'nodes') refreshAll();
}

function renderRole() {
  $$('[data-admin-only]').forEach((element) => { element.hidden = !state.isAdmin; });
  $('#current-role').textContent = state.isAdmin ? '管理员视图' : '普通用户视图';
  $('#role-detail').textContent = state.isAdmin ? '可管理图片与节点' : '浏览与检索';
  $('#role-avatar').textContent = state.isAdmin ? '管' : '访';
  $('#role-action').textContent = state.isAdmin ? '退出管理' : '管理员登录';
  $('#records-nav-label').textContent = state.isAdmin ? ADMIN_RECORDS_PAGE[0] : PAGES.records[0];
}

async function roleAction(event) {
  if (!state.isAdmin) {
    const form = $('#login-form');
    form.reset();
    form.elements.password.type = 'password';
    $('#password-toggle').setAttribute('aria-pressed', 'false');
    $('#password-toggle').setAttribute('aria-label', '显示密码');
    formStatus($('#login-status'));
    $('#login-dialog').showModal();
    return;
  }
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api('/api/session', 'DELETE');
    if (location.hash === '#nodes') history.replaceState(null, '', '#search');
    location.reload();
  } catch (error) {
    notice(error.message, true);
    button.disabled = false;
  }
}

async function login(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const status = $('#login-status');
  const button = $('button[type="submit"]', form);
  button.disabled = true;
  formStatus(status, '正在登录…');
  try {
    await api('/api/session', 'POST', { password: form.elements.password.value });
    history.replaceState(null, '', '#records');
    location.reload();
  } catch (error) {
    formStatus(status, error.message, true);
    button.disabled = false;
  }
}

function bindSearchPage() {
  $('#search-form').addEventListener('submit', search);
  $('#search-model').addEventListener('change', updateVectorHint);
  $('#clear-query').addEventListener('click', clearQuery);
  $('.query-modes').addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const tabs = $$('[data-query-mode]', event.currentTarget);
    const index = tabs.indexOf(event.target);
    if (index === -1) return;
    event.preventDefault();
    const next = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1)
      : tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
    setQueryMode(next.dataset.queryMode);
    next.focus();
  });

  $('#query-file').addEventListener('change', (event) => {
    const file = event.target.files[0];
    if (file) useQuery(file, file.name);
  });
  const drop = $('#query-drop');
  drop.addEventListener('dragover', (event) => {
    event.preventDefault();
    drop.classList.add('drag');
  });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
  drop.addEventListener('drop', (event) => {
    event.preventDefault();
    drop.classList.remove('drag');
    const file = event.dataTransfer.files[0];
    if (file) useQuery(file, file.name);
  });
  $('#samples').addEventListener('click', (event) => {
    const sample = event.target.closest('[data-source]');
    if (sample) useQuery(sample.dataset.source, sample.dataset.name, $('img', sample).getAttribute('src'));
  });
  $('#case-grid').addEventListener('click', selectPhotoCase);
  $('#photo-import').addEventListener('click', importPhotoCases);

  $('#empty-upload').addEventListener('click', () => $('#query-file').click());
  $('#empty-cases').addEventListener('click', () => {
    const cases = $('#photo-cases');
    if (cases && !cases.hidden) {
      cases.scrollIntoView({ block: 'start', behavior: 'smooth' });
      $('.case-card', cases)?.focus({ preventScroll: true });
    }
  });
  $('#empty-gallery').addEventListener('click', () => { location.hash = '#records'; });

  document.addEventListener('paste', (event) => {
    if (state.page !== 'search') return;
    const file = [...(event.clipboardData?.files || [])].find((item) => item.type.startsWith('image/'));
    if (!file) return;
    event.preventDefault();
    useQuery(file, file.name);
  });
}

function bindRecordsPage() {
  const filterForm = $('#filter-form');
  filterForm.addEventListener('submit', (event) => {
    event.preventDefault();
    applyFilters(event.currentTarget);
  });
  filterForm.addEventListener('reset', () => { clearFilters(); });
  filterForm.elements.limit.addEventListener('change', () => applyFilters(filterForm));
  $('#find-form').addEventListener('submit', (event) => {
    event.preventDefault();
    showRecord(paramsOf(event.currentTarget).id || '');
  });
  $('#previous-page').addEventListener('click', previousPage);
  $('#next-page').addEventListener('click', nextPage);
  $('#active-filters').addEventListener('click', (event) => {
    const button = event.target.closest('[data-filter-key]');
    if (button) removeFilter(button.dataset.filterKey);
  });
}

async function copyText(value) {
  try {
    await navigator.clipboard.writeText(value);
    notice('已复制到剪贴板');
  } catch {
    notice('无法写入剪贴板，请手动选择文本复制。', true);
  }
}

function bindDialogsAndNav() {
  $('#role-action').addEventListener('click', roleAction);
  $('#login-form').addEventListener('submit', login);
  $('#password-toggle').addEventListener('click', () => {
    const input = $('#login-form').elements.password;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    $('#password-toggle').setAttribute('aria-pressed', String(show));
    $('#password-toggle').setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
  });
  $('#refresh-nodes').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await refreshAll();
    } finally {
      button.disabled = false;
    }
  });
  $('#schema-node').addEventListener('change', refreshNodeSchema);
  $('#schema-table').addEventListener('change', renderLocalRelation);
  $('#refresh-table-rows').addEventListener('click', () => changeTablePage(0));
  $('#previous-table-rows').addEventListener('click', () => changeTablePage(-1));
  $('#next-table-rows').addEventListener('click', () => changeTablePage(1));
  $('#import-form').addEventListener('submit', importImages);
  $('#import-form').elements.files.addEventListener('change', updateImportSummary);
  $('#demo-button').addEventListener('click', importSynthetic);
  $('#notice-close').addEventListener('click', hideNotice);
  $('.skip-link').addEventListener('click', (event) => {
    event.preventDefault();
    $('#main-content').focus();
  });

  const importDrop = $('#import-drop');
  const importFiles = $('#import-form').elements.files;
  ['dragenter', 'dragover'].forEach((type) => importDrop.addEventListener(type, (event) => {
    event.preventDefault();
    importDrop.classList.add('drag');
  }));
  ['dragleave', 'dragend'].forEach((type) => importDrop.addEventListener(type, () => importDrop.classList.remove('drag')));
  importDrop.addEventListener('drop', (event) => {
    event.preventDefault();
    importDrop.classList.remove('drag');
    if (!event.dataTransfer.files.length) return;
    importFiles.files = event.dataTransfer.files;
    updateImportSummary();
  });

  $$('dialog').forEach((dialog) => {
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close();
    });
  });

  document.addEventListener('click', (event) => {
    const target = event.target.closest('button, [data-copy]');
    if (!target) return;
    if (state.isAdmin && target.hasAttribute('data-import')) $('#import-dialog').showModal();
    if (target.hasAttribute('data-close')) target.closest('dialog').close();
    if (target.hasAttribute('data-record')) showRecord(target.dataset.record);
    if (target.dataset.queryMode) setQueryMode(target.dataset.queryMode);
    if (target.dataset.copy) copyText(target.dataset.copy);
  });
  window.addEventListener('hashchange', navigate);
}

function bind() {
  bindSearchPage();
  bindRecordsPage();
  bindDialogsAndNav();
  $$('[data-capture-filters]').forEach(addCaptureFilters);
}

/** Refresh every count after a record is imported, edited, or deleted. */
on('data-changed', async () => {
  await refreshAll();
  await refreshSamples();
  if (state.page === 'records') await resetRecords();
});

on('record-query', ({ record, mode }) => {
  useRecordQuery(record, mode);
  if (state.page !== 'search') {
    history.pushState(null, '', '#search');
    navigate();
  }
  (mode === 'vector' ? $('#query-vector-text') : $('.search-submit')).focus();
});

async function initialize() {
  try {
    state.isAdmin = (await api('/api/session')).role === 'admin';
  } catch (error) {
    notice(error.message, true);
  }
  renderRole();
  bind();
  navigate();
  if (state.page !== 'nodes') await refreshAll();
  await Promise.all([refreshSamples(), loadPhotoCases()]);
}

initialize();
