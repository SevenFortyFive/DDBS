/**
 * Capture (EXIF) editor and the shared advanced-filter markup.
 *
 * The editor submits only fields the user changed; `saveRecord` compares the
 * inputs with the values captured when the dialog opened.
 */

import { esc } from './dom.js';
import { CAPTURE_FIELDS, CAPTURE_SOURCE_NAMES, RANGE_FIELDS } from './labels.js';

/** Render the editable capture fieldset shown in the record dialog. */
export function captureEditor(capture) {
  const source = CAPTURE_SOURCE_NAMES[capture.source] || '暂无拍摄信息';
  const fields = CAPTURE_FIELDS.map(([key, label, attributes]) => {
    const value = key === 'captured_at' ? capture[key]?.slice(0, 19) : capture[key];
    return `<label class="field">${label}<input data-capture="${key}" ${attributes} value="${esc(value)}"></label>`;
  }).join('');
  return `<fieldset class="capture-editor"><legend>拍摄信息</legend>
    <p class="subtle" id="capture-source">${source} · 时间按拍摄地本地时间填写</p>
    <div class="capture-grid">${fields}</div></fieldset>`;
}

/** Build the advanced-filter fieldsets shared by search and record browsing. */
function captureFilterMarkup(includeNameFilter) {
  const nameFilter = includeNameFilter
    ? '<label class="field">文件名关键词 <input name="name_contains" maxlength="160"></label>'
    : '';
  const ranges = RANGE_FIELDS.map(([field, label, attributes]) => `<div class="field"><span>${label}</span>
    <div class="range-inputs">
      <input name="${field}_min" type="number" ${attributes} aria-label="${label}最小值" placeholder="最小值">
      <input name="${field}_max" type="number" ${attributes} aria-label="${label}最大值" placeholder="最大值">
    </div></div>`).join('');

  return `
    <fieldset class="metadata-filter-group"><legend>文件</legend><div class="capture-filter-fields">
      ${nameFilter}
      <label class="field">标签 <input name="tags" maxlength="1024" placeholder="多个用逗号分隔，全部匹配"></label>
      <label class="field">格式 <select name="mime"><option value="">全部</option>
        <option value="image/jpeg">JPEG</option><option value="image/png">PNG</option>
        <option value="image/webp">WebP</option></select></label>
      <label class="field">像素方向 <select name="orientation"><option value="">全部</option>
        <option value="landscape">横图</option><option value="portrait">竖图</option>
        <option value="square">方图</option></select></label>
    </div></fieldset>
    <fieldset class="metadata-filter-group"><legend>拍摄信息</legend><div class="capture-filter-fields">
      <label class="field">相机品牌 <input name="camera_make" maxlength="120"></label>
      <label class="field">相机型号 <input name="camera_model" placeholder="例如：NIKON D40" maxlength="120"></label>
      <label class="field">镜头品牌 <input name="lens_make" maxlength="120"></label>
      <label class="field">镜头型号 <input name="lens_model" maxlength="120"></label>
      <label class="field">拍摄起日 <input name="captured_from" type="date"></label>
      <label class="field">拍摄止日 <input name="captured_to" type="date"></label>
      <label class="field">信息来源 <select name="capture_source"><option value="">全部</option>
        <option value="exif">EXIF</option><option value="manual">手动维护</option>
        <option value="none">无拍摄信息</option></select></label>
    </div></fieldset>
    <fieldset class="metadata-filter-group"><legend>参数范围</legend>
      <div class="capture-filter-fields">${ranges}</div>
    </fieldset>`;
}

/** Fill every `<details data-capture-filters>` panel with its filter fields. */
export function addCaptureFilters(panel) {
  panel.insertAdjacentHTML('beforeend', captureFilterMarkup(panel.closest('#search-form') !== null));
}

/** Return only the capture inputs that changed and are still enabled. */
export function collectCaptureChanges(inputs, before) {
  return Object.fromEntries([...before]
    .filter(([input, value]) => !input.disabled && input.value !== value)
    .map(([input]) => [input.dataset.capture, input.value.trim() || null]));
}
