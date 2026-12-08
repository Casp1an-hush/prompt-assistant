/* 提示词库视图：收藏、评分、启用、导入导出、注入透明。
   独立模块，app.js 只负责在切换到 library 时调用 initLibrary。 */

import {
  libList, libCreate, libUpdate, libDelete, libEffective, libImport, libExportUrl,
} from './api.js';
import { $, toast, formatTime } from './ui.js';
import { t } from './i18n.js';

let items = [];
let editingId = null;
let currentTag = '';
let initialized = false;

export function initLibrary() {
  if (initialized) {
    load();
    return;
  }
  initialized = true;
  bind();
  load();
}

function bind() {
  $('libAddBtn').addEventListener('click', () => openEditor(null));
  $('libEditorClose').addEventListener('click', closeEditor);
  $('libCancel').addEventListener('click', closeEditor);
  $('libSave').addEventListener('click', save);
  $('libEffectiveBtn').addEventListener('click', showEffective);
  $('libEffectiveClose').addEventListener('click', () => { $('libEffective').hidden = true; });
  $('libExportBtn').addEventListener('click', () => { window.location.href = libExportUrl; });
  $('libImportBtn').addEventListener('click', () => $('libImportFile').click());
  $('libImportFile').addEventListener('change', onImportFile);
  let timer;
  $('libSearch').addEventListener('input', (e) => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      currentTag = e.target.value.trim();
      load();
    }, 250);
  });
}

async function load() {
  try {
    const data = await libList(currentTag);
    items = data.items || [];
    render();
    await loadEffectiveNote();
  } catch (error) {
    toast(error.message || t('lib.loadFailed'));
  }
}

async function loadEffectiveNote() {
  try {
    const data = await libEffective();
    const note = $('libInjectText');
    if (!data.enabled) {
      note.textContent = t('lib.injectOff');
    } else if (!data.items || data.items.length === 0) {
      note.textContent = t('lib.injectEmpty');
    } else {
      note.textContent = t('lib.injectOn', { n: data.items.length });
    }
  } catch { /* 注入说明只是提示，失败不影响主流程 */ }
}

function render() {
  const list = $('libList');
  const empty = $('libEmpty');
  list.replaceChildren();
  empty.hidden = items.length > 0;

  for (const item of items) {
    const card = document.createElement('article');
    card.className = 'lib-card' + (item.enabled ? '' : ' lib-card--off');

    const head = document.createElement('div');
    head.className = 'lib-card-head';
    const score = document.createElement('span');
    score.className = 'lib-score';
    score.textContent = '★ ' + item.score;
    const tags = document.createElement('span');
    tags.className = 'lib-tags';
    tags.textContent = (item.tags || []).join(' · ');
    head.append(score, tags);

    const body = document.createElement('p');
    body.className = 'lib-card-text';
    body.textContent = item.text;

    const meta = document.createElement('div');
    meta.className = 'lib-card-meta';
    meta.textContent = formatTime(item.created_at);
    if (item.source_url) {
      const link = document.createElement('a');
      link.href = item.source_url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = t('lib.source');
      meta.appendChild(link);
    }

    const ops = document.createElement('div');
    ops.className = 'lib-card-ops';
    ops.append(
      opButton('↑', () => bumpScore(item, 1), t('lib.scoreUp')),
      opButton('↓', () => bumpScore(item, -1), t('lib.scoreDown')),
      opButton(item.enabled ? '◉' : '○', () => toggle(item), t('lib.toggle')),
      opButton('✎', () => openEditor(item), t('lib.edit')),
      opButton('×', () => remove(item), t('lib.delete')),
    );

    card.append(head, body, meta, ops);
    list.appendChild(card);
  }
}

function opButton(label, onClick, title) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'lib-op';
  b.textContent = label;
  b.title = title;
  b.addEventListener('click', onClick);
  return b;
}

async function bumpScore(item, delta) {
  const next = Math.max(0, Math.min(10, item.score + delta));
  try {
    await libUpdate(item.id, { score: next });
    load();
  } catch (error) { toast(error.message); }
}

async function toggle(item) {
  try {
    await libUpdate(item.id, { enabled: !item.enabled });
    load();
  } catch (error) { toast(error.message); }
}

async function remove(item) {
  if (!window.confirm(t('lib.confirmDelete'))) return;
  try {
    await libDelete(item.id);
    toast(t('toast.deleted'));
    load();
  } catch (error) { toast(error.message); }
}

function openEditor(item) {
  editingId = item ? item.id : null;
  $('libEditorTitle').textContent = item ? t('lib.editorEdit') : t('lib.editorNew');
  $('libText').value = item ? item.text : '';
  $('libSource').value = item ? item.source_url : '';
  $('libTags').value = item ? (item.tags || []).join(', ') : '';
  $('libScore').value = item ? item.score : 5;
  $('libEnabled').checked = item ? item.enabled : true;
  $('libEditor').hidden = false;
  $('libText').focus();
}

function closeEditor() {
  $('libEditor').hidden = true;
  editingId = null;
}

async function save() {
  const payload = {
    text: $('libText').value.trim(),
    source_url: $('libSource').value.trim(),
    tags: $('libTags').value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
    score: parseInt($('libScore').value, 10) || 0,
    enabled: $('libEnabled').checked,
  };
  if (!payload.text) {
    toast(t('lib.textRequired'));
    return;
  }
  try {
    if (editingId) await libUpdate(editingId, payload);
    else await libCreate(payload);
    toast(t('toast.saved'));
    closeEditor();
    load();
  } catch (error) { toast(error.message); }
}

async function showEffective() {
  try {
    const data = await libEffective();
    $('libEffectiveBody').textContent = data.injection || t('lib.noInjection');
    $('libEffective').hidden = false;
  } catch (error) { toast(error.message); }
}

async function onImportFile(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    const parsed = JSON.parse(text);
    const arr = Array.isArray(parsed) ? parsed : (parsed.items || []);
    const result = await libImport(arr);
    toast(t('lib.imported', { n: result.imported }));
    load();
  } catch (error) {
    toast(t('lib.importFailed') + '：' + error.message);
  } finally {
    event.target.value = '';
  }
}

/** 语言切换后重绘动态文案。 */
export function refreshLibrary() {
  if (!initialized) return;
  render();
  loadEffectiveNote();
}
