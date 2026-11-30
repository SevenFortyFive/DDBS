"""EXIF extraction, capture validation, and capture filters.

Capture data is kept in five numeric columns and two normalised equipment
tables so a node can filter by camera, lens, date, and exposure range without
scanning opaque text. ``field_value`` is the single validator used by both the
EXIF reader and the JSON API; invalid EXIF tags are simply skipped, while
invalid API values raise :class:`~vector_db.errors.Problem`.
"""

import math
import re
from datetime import date, datetime

from PIL import ExifTags

from ..errors import Problem


IDENTITY_FIELDS = ('camera_make', 'camera_model', 'lens_make', 'lens_model')
NUMBERS = {
    'exposure_seconds': ('曝光时间', 0, 86400), 'f_number': ('光圈', 0, 1024),
    'focal_length_mm': ('焦距', 0, 100000), 'exposure_bias_ev': ('曝光补偿', -100, 100),
    'iso': ('ISO', 1, 10_000_000),
}
FIELDS = ('captured_at', 'timezone_offset', *IDENTITY_FIELDS, *NUMBERS)
CAPTURE_COLUMNS = ('captured_at', 'timezone_offset', *NUMBERS)
DATETIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?')
OFFSET = re.compile(r'[+-](?:[01]\d|2[0-3]):[0-5]\d')


def clean_text(value, name):
    """Trim a camera or lens name and reject control characters."""
    if not isinstance(value, str):
        raise Problem(400, f'{name}须为文本')
    value = value.strip()
    if len(value) > 120 or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise Problem(400, f'{name}须为不含控制字符的文本，最多 120 字')
    return value or None


def field_value(key, value):
    """Validate one capture field and return its stored representation.

    Empty values become ``None`` so a cleared field removes the column value.
    """
    if value is None or value == '':
        return None
    if key == 'captured_at':
        if isinstance(value, str) and DATETIME.fullmatch(value):
            try:
                return datetime.fromisoformat(value).isoformat()
            except ValueError:
                pass
        raise Problem(400, '拍摄时间格式应为 YYYY-MM-DDTHH:MM[:SS]，时区单独填写')
    if key == 'timezone_offset':
        if isinstance(value, str) and OFFSET.fullmatch(value):
            return value
        raise Problem(400, '时区偏移格式应为 +08:00 或 -05:00')
    if key in IDENTITY_FIELDS:
        return clean_text(value, '相机或镜头名称')

    name, lower, upper = NUMBERS[key]
    try:
        number = float(value) if not isinstance(value, bool) else math.nan
    except (ValueError, TypeError, OverflowError):
        number = math.nan
    valid = math.isfinite(number) and lower <= number <= upper and (lower != 0 or number > 0)
    if not valid or (key == 'iso' and not number.is_integer()):
        raise Problem(400, f'{name}数值无效')
    return int(number) if key == 'iso' else number


def validate_capture(values):
    """Validate a capture object from the JSON API and drop unknown keys."""
    if not isinstance(values, dict) or not values.keys() <= set(FIELDS):
        raise Problem(400, '拍摄信息包含未知字段或格式不正确')
    return {key: field_value(key, value) for key, value in values.items()}


def metadata_filters(source):
    """Validate the capture filters shared by browsing and searching."""
    result = {key: cleaned for key in IDENTITY_FIELDS
              if source.get(key) not in (None, '')
              if (cleaned := clean_text(source[key], '相机或镜头名称'))}
    for key in ('captured_from', 'captured_to'):
        value = source.get(key)
        if value in (None, ''):
            continue
        try:
            if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError()
            result[key] = date.fromisoformat(value).isoformat()
        except ValueError as error:
            raise Problem(400, '拍摄日期范围须使用 YYYY-MM-DD') from error
    if result.get('captured_from', '') > result.get('captured_to', '9999-12-31'):
        raise Problem(400, '拍摄起始日期不能晚于结束日期')
    for key, (name, _, _) in NUMBERS.items():
        minimum, maximum = f'{key}_min', f'{key}_max'
        for bound in (minimum, maximum):
            value = field_value(key, source.get(bound))
            if value is not None:
                result[bound] = value
        if minimum in result and maximum in result and result[minimum] > result[maximum]:
            raise Problem(400, f'{name}最小值不能大于最大值')
    return result


def exif_fields(image):
    """Read the capture fields Pillow exposes, skipping malformed tags."""
    try:
        main = image.getexif()
    except (OSError, SyntaxError, TypeError, ValueError, OverflowError, IndexError):
        return {}
    try:
        sub = main.get_ifd(ExifTags.IFD.Exif)
    except (OSError, SyntaxError, TypeError, ValueError, OverflowError, IndexError):
        sub = {}

    def tag(code):
        return sub.get(code, main.get(code))

    values = {
        'camera_make': tag(271), 'camera_model': tag(272), 'lens_make': tag(42035), 'lens_model': tag(42036),
        'exposure_seconds': tag(33434), 'f_number': tag(33437), 'iso': tag(34855),
        'focal_length_mm': tag(37386), 'exposure_bias_ev': tag(37380),
    }
    if isinstance(values['iso'], (tuple, list)):
        values['iso'] = next(iter(values['iso']), None)
    # Prefer the original capture time (36867) over the digitised time (36868);
    # keep the sub-second tag and UTC offset that belong to the chosen one.
    for time_code, offset_code, fraction_code in ((36867, 36881, 37521), (36868, 36882, 37522)):
        raw = tag(time_code)
        if not isinstance(raw, str):
            continue
        try:
            timestamp = datetime.strptime(raw.strip(' \x00'), '%Y:%m:%d %H:%M:%S')
        except ValueError:
            continue
        fraction = tag(fraction_code)
        if isinstance(fraction, str) and re.fullmatch(r'[0-9]+', fraction.strip(' \x00')):
            microseconds = fraction.strip(' \x00')[:6].ljust(6, '0')
            timestamp = timestamp.replace(microsecond=int(microseconds))
        values.update(captured_at=timestamp.isoformat(), timezone_offset=tag(offset_code))
        break

    result = {}
    for key, value in values.items():
        if isinstance(value, str):
            value = value.strip(' \x00')
        try:
            normalized = field_value(key, value)
        except Problem:
            continue
        if normalized is not None:
            result[key] = normalized
    return result
