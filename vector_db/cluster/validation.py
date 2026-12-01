"""Validation for requests sent by the browser to the coordinator.

The coordinator receives untrusted JSON, so every field is checked here before
it reaches a storage node. Keeping the checks in one module lets
``coordinator.py`` read as orchestration code instead of validation code.
"""

import re
from ntpath import basename

from ..errors import Problem
from ..images.capture import metadata_filters
from ..images.features import IMAGE_TYPES, decode_base64, describe_versions


# Image identifiers encode the logical shard and the record key, for example
# ``s02-6f1c...``. The coordinator routes by the shard prefix.
IMAGE_ID = re.compile(r's([0-9]{2,9})-([0-9a-f]{32})')

# Free-text filters and the maximum length accepted for each one.
TEXT_FILTERS = {'name_contains': ('文件名关键词', 160)}

# Enumerated filters and the values the browser may send.
OPTION_FILTERS = {
    'mime': ('图片格式', tuple(IMAGE_TYPES.values())),
    'orientation': ('图片方向', ('landscape', 'portrait', 'square')),
    'capture_source': ('拍摄信息来源', ('exif', 'manual', 'none')),
}

MAX_REVISION = 999_999_999


def label(value: object, name: str, maximum: int = 80) -> str:
    """Return a trimmed non-empty string no longer than ``maximum`` characters."""
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise Problem(400, f'{name}须为 1–{maximum} 个字符')
    return value.strip()


def integer(value: object, name: str, lower: int, upper: int) -> int:
    """Parse a decimal integer from JSON and check its inclusive range."""
    if not isinstance(value, (int, str)) or isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,9}', str(value)):
        raise Problem(400, f'{name}须为 {lower}–{upper} 之间的整数')
    converted = int(value)
    if not lower <= converted <= upper:
        raise Problem(400, f'{name}须为 {lower}–{upper} 之间的整数')
    return converted


def revision(value: object) -> int:
    """Validate the optimistic-locking revision submitted with an edit."""
    return integer(value, '版本号', 1, MAX_REVISION)


def table_page(params):
    """Validate the table and bound the amount of data in an inspection response."""
    name = params.get('table', '')
    if not name or len(name) > 255:
        raise Problem(400, '请指定有效的表名')
    return name, integer(params.get('limit', 10), '每页行数', 1, 50), integer(
        params.get('offset', 0), '起始行数', 0, 999_999_999)


def projection_of(source, *, default='summary'):
    """Validate the shared browse and search result projections."""
    projection = source.get('projection', default)
    if projection not in ('card', 'summary'):
        raise Problem(400, '查询投影须为 card 或 summary')
    return projection


def filename(value: object) -> str:
    """Keep only the base name of an uploaded file and validate its length."""
    return label(basename(label(value, '文件名', 160)), '文件名', 160)


def tag_list(values) -> list[str]:
    """Validate and deduplicate up to 12 exact tag names."""
    if not isinstance(values, list) or len(values) > 12:
        raise Problem(400, '标签须为数组，最多 12 个标签')
    names = [label(value, '标签', 40) for value in values]
    if any(re.search(r'[,，\x00-\x1f\x7f]', name) for name in names):
        raise Problem(400, '单个标签不能包含逗号或控制字符')
    return list(dict.fromkeys(names))


def filters_of(source: dict) -> dict:
    """Collect and validate every filter shared by browsing and searching."""
    filters = {}
    for key, name in (('dataset', '数据集'), ('category', '类别')):
        if source.get(key) not in (None, ''):
            filters[key] = label(source[key], name)
    if source.get('tags') not in (None, ''):
        values = source['tags']
        if isinstance(values, str):
            values = [part for part in re.split('[,，]', values) if part.strip()]
        filters['tags'] = tag_list(values)

    for key, (name, maximum) in TEXT_FILTERS.items():
        if source.get(key) not in (None, ''):
            filters[key] = label(source[key], name, maximum)

    for key, (name, allowed) in OPTION_FILTERS.items():
        value = source.get(key)
        if value in (None, ''):
            continue
        if value not in allowed:
            raise Problem(400, f'{name}筛选值无效')
        filters[key] = value

    return {**filters, **metadata_filters(source)}


def prepare_image(encoded: object, *, include_resnet=False) -> dict:
    """Decode an uploaded image and extract the enabled vector versions."""
    embeddings, mime, asset = describe_versions(decode_base64(encoded), include_resnet=include_resnet)
    return {'image': encoded, 'mime': mime, 'asset': asset, 'embeddings': embeddings}
