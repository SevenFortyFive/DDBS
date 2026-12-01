/**
 * UI labels and field definitions that mirror the API field names.
 */

export const PAGES = {
  search: ['以图搜图', '上传查询图片，按相似度找到图库中的匹配记录。'],
  records: ['图库浏览', '按数据集、类别、标签或拍摄信息筛选图片。'],
  nodes: ['数据库设计', '查看节点状态、数据分片与 SQLite 表。'],
};

export const ADMIN_RECORDS_PAGE = ['图片管理', '导入图片、维护元数据和向量，并查看记录修订。'];

export const PAGE_EYEBROWS = {
  search: 'SEARCH · DISTRIBUTED IMAGE VECTOR DB',
  records: 'LIBRARY · DISTRIBUTED IMAGE VECTOR DB',
  adminRecords: 'MANAGE · DISTRIBUTED IMAGE VECTOR DB',
  nodes: 'CLUSTER · DISTRIBUTED IMAGE VECTOR DB',
};

export const STRATEGY_NAMES = {
  hybrid: '数据集分片 + 局部哈希',
  hash: '图片编号哈希',
  dataset: '按数据集分片',
};

/** Zero-pad a logical shard id for display, e.g. 2 -> "s02". */
export function shardLabel(id) {
  return `s${String(id).padStart(2, '0')}`;
}

export const RESNET_MODEL = 'resnet18-imagenet1k-v1';
export const MODEL_NAMES = {
  [RESNET_MODEL]: 'ResNet-18（ImageNet）',
  'spatial-texture-v2': '融合颜色、结构与纹理',
  'color-spatial-gradient-v1': '旧版颜色与梯度',
};

export const CAPTURE_SOURCE_NAMES = {
  exif: '来自 EXIF',
  manual: '已手动维护',
  none: '暂无拍摄信息',
};

/** Editable capture fields, in the order shown in the detail dialog. */
export const CAPTURE_FIELDS = [
  ['captured_at', '拍摄时间', 'type="datetime-local" step="1"'],
  ['timezone_offset', '时区偏移', 'maxlength="6" placeholder="+08:00"'],
  ['camera_make', '相机品牌', 'maxlength="120"'],
  ['camera_model', '相机型号', 'maxlength="120"'],
  ['lens_make', '镜头品牌', 'maxlength="120"'],
  ['lens_model', '镜头型号', 'maxlength="120"'],
  ['exposure_seconds', '曝光时间（秒）', 'type="number" min="0" step="any" placeholder="0.008"'],
  ['f_number', '光圈（f/）', 'type="number" min="0" step="any"'],
  ['focal_length_mm', '焦距（mm）', 'type="number" min="0" step="any"'],
  ['iso', 'ISO', 'type="number" min="1" step="1"'],
  ['exposure_bias_ev', '曝光补偿（EV）', 'type="number" step="any"'],
];

/** Numeric capture filters rendered as a minimum and a maximum input. */
export const RANGE_FIELDS = [
  ['iso', 'ISO', 'min="1" step="1"'],
  ['f_number', '光圈（f/）', 'min="0" step="any"'],
  ['focal_length_mm', '焦距（mm）', 'min="0" step="any"'],
  ['exposure_seconds', '曝光时间（秒）', 'min="0" step="any"'],
  ['exposure_bias_ev', '曝光补偿（EV）', 'step="any"'],
];
