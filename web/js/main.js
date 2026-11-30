/**
 * Application bootstrap: navigation, event wiring, and data refresh.
 *
 * Page modules export focused functions; this module is the only place that
 * knows about element ids shared across pages (dialogs, forms, nav links).
 */

import { api } from './api.js';
import { addCaptureFilters } from './capture.js';
import { refreshNodeSchema, renderLocalRelation } from './cluster-catalog.js';
import { refreshSamples, refreshStatus } from './cluster.js';
import { $, $$, formStatus, notice, paramsOf } from './dom.js';
import { on } from './events.js';
import { importImages, importPhotoCases, importSynthetic, loadPhotoCases, selectPhotoCase } from './importer.js';
import { ADMIN_RECORDS_PAGE, PAGES } from './labels.js';
import { applyFilters, clearFilters, nextPage, previousPage, renderRecords, resetRecords, setRecordView, showRecord } from './records.js';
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
  const labels = state.isAdmin && page === 'records' ? ADMIN_RECORDS_PAGE : PAGES[page];
  [$('#page-title').textContent, $('#page-description').textContent] = labels;
  document.title = `${labels[0]} · 图片向量库`;

  if (page === 'records') renderRecords();
  if (page === 'nodes') refreshAll();
}

function renderRole() {
  $$('[data-admin-only]').forEach((element) => { element.hidden = !state.isAdmin; });
  $('#current-role').textContent = state.isAdmin ? '管理员视图' : '普通用户视图';
  $('#role-action').textContent = state.isAdmin ? '退出管理' : '管理员登录';
  $('#records-nav-label').textContent = state.isAdmin ? ADMIN_RECORDS_PAGE[0] : PAGES.records[0];
}

async function roleAction(event) {
  if (!state.isAdmin) {
    $('#login-form').reset();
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
  $('#query-drop').addEventListener('dragover', (event) => {
    event.preventDefault();
    event.currentTarget.classList.add('drag');
  });
  $('#query-drop').addEventListener('dragleave', (event) => event.currentTarget.classList.remove('drag'));
  $('#query-drop').addEventListener('drop', (event) => {
    event.preventDefault();
    event.currentTarget.classList.remove('drag');
    const file = event.dataTransfer.files[0];
    if (file) useQuery(file, file.name);
  });
  $('#samples').addEventListener('click', (event) => {
    const sample = event.target.closest('[data-source]');
    if (sample) useQuery(sample.dataset.source, sample.dataset.name, $('img', sample).getAttribute('src'));
  });
  $('#case-grid').addEventListener('click', selectPhotoCase);
  $('#photo-import').addEventListener('click', importPhotoCases);
}

function bindRecordsPage() {
  $('#filter-form').addEventListener('submit', (event) => {
    event.preventDefault();
    applyFilters(event.currentTarget);
  });
  $('#filter-form').addEventListener('reset', () => { clearFilters(); });
  $('#find-form').addEventListener('submit', (event) => {
    event.preventDefault();
    showRecord(paramsOf(event.currentTarget).id || '');
  });
  $('#previous-page').addEventListener('click', previousPage);
  $('#next-page').addEventListener('click', nextPage);
  $('.view-modes').addEventListener('click', (event) => {
    const button = event.target.closest('[data-record-view]');
    if (button) setRecordView(button.dataset.recordView);
  });
}

function bindDialogsAndNav() {
  $('#role-action').addEventListener('click', roleAction);
  $('#login-form').addEventListener('submit', login);
  $('#refresh-nodes').addEventListener('click', refreshAll);
  $('#schema-node').addEventListener('change', refreshNodeSchema);
  $('#schema-table').addEventListener('change', renderLocalRelation);
  $('#import-form').addEventListener('submit', importImages);
  $('#import-form').elements.files.addEventListener('change', () => formStatus($('#import-report')));
  $('#demo-button').addEventListener('click', importSynthetic);
  $('.skip-link').addEventListener('click', (event) => {
    event.preventDefault();
    $('#main-content').focus();
  });

  document.addEventListener('click', (event) => {
    const target = event.target.closest('button');
    if (!target) return;
    if (state.isAdmin && target.hasAttribute('data-import')) $('#import-dialog').showModal();
    if (target.hasAttribute('data-close')) target.closest('dialog').close();
    if (target.hasAttribute('data-record')) showRecord(target.dataset.record);
    if (target.dataset.queryMode) setQueryMode(target.dataset.queryMode);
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
