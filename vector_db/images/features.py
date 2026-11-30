"""Image decoding, vector models, and the shared normalisation rule.

The system supports two classic model versions and the optional ResNet encoder:

- ``color-spatial-gradient-v1``: the original 208-dimension descriptor;
- ``spatial-texture-v2``: the old descriptor concatenated with the 178-dimension
  multi-region descriptor, giving a 386-dimension vector whose cosine score is
  a ``0.4 / 0.6`` blend of the two parts.
- ``resnet18-imagenet1k-v1``: the 512-dimension global-average-pooled descriptor.

Vectors are always scaled by their peak absolute value and then L2-normalised
before they are stored, so every model version shares one cosine kernel.
"""

import base64
import binascii
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from ..errors import Problem
from .capture import exif_fields
from .resnet import extract_resnet
from .visual_features import SPATIAL_DIMENSION, spatial_texture, unit


LEGACY_MODEL = 'color-spatial-gradient-v1'
MODEL = 'spatial-texture-v2'
RESNET_MODEL = 'resnet18-imagenet1k-v1'
CLASSIC_DIMENSIONS = {MODEL: 208 + SPATIAL_DIMENSION, LEGACY_MODEL: 208}
MODEL_DIMENSIONS = {**CLASSIC_DIMENSIONS, RESNET_MODEL: 512}
DIMENSION = MODEL_DIMENSIONS[MODEL]
IMAGE_LIMIT = 5 * 1024 * 1024
IMAGE_TYPES = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}
MAX_PIXELS = 24_000_000
THUMBNAIL_SIZE = (384, 384)


def decode_base64(value):
    """Decode a base64 image payload and enforce the upload size limit."""
    if not isinstance(value, str) or len(value) > 4 * ((IMAGE_LIMIT + 2) // 3):
        raise Problem(400, '图片必须为 JPEG、PNG 或 WebP，单张最大 5 MiB')
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as error:
        raise Problem(400, '图片数据格式无效') from error
    if not data or len(data) > IMAGE_LIMIT:
        raise Problem(400, '图片为空或超过 5 MiB')
    return data


def resolve_model(model=None, vector=None):
    """Pick a model version, using a known unique dimension for raw vectors."""
    if model is None:
        if isinstance(vector, (list, tuple)):
            for name, dimension in MODEL_DIMENSIONS.items():
                if len(vector) == dimension:
                    return name
        return MODEL
    if not isinstance(model, str) or model not in MODEL_DIMENSIONS:
        raise Problem(400, '不支持的特征模型')
    return model


def normalize(values, model=MODEL):
    """Validate a vector for ``model`` and return normalised little-endian float32.

    Scaling by the peak first keeps large manual values finite before the L2
    normalisation, and makes the stored magnitudes comparable across models.
    """
    dimension = MODEL_DIMENSIONS[model]
    try:
        vector = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as error:
        raise Problem(400, '特征向量必须是数值数组') from error
    if vector.shape != (dimension,) or not np.isfinite(vector).all():
        raise Problem(400, f'特征模型 {model} 需要 {dimension} 个有限数值')
    peak = float(np.max(np.abs(vector)))
    if peak == 0:
        raise Problem(400, '特征向量的范数必须大于零')
    scaled = vector / peak
    return (scaled / np.linalg.norm(scaled)).astype('<f4')


@contextmanager
def open_image(data):
    """Yield the decoded image and its MIME type, or raise a 400 ``Problem``."""
    try:
        with Image.open(BytesIO(data)) as original:
            mime = IMAGE_TYPES.get(original.format)
            if mime is None or original.width * original.height > MAX_PIXELS:
                raise Problem(400, '图片格式不支持或像素数超过 2400 万')
            yield original, mime
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, ValueError) as error:
        raise Problem(400, '无法解码图片') from error


def file_metadata(original, data, preview):
    """Build the stored file metadata: size, hash, EXIF, and a JPEG thumbnail."""
    preview = preview.copy()
    preview.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
    output = BytesIO()
    preview.save(output, format='JPEG', quality=86, optimize=True)
    return {'width': original.width, 'height': original.height, 'sha256': sha256(data).hexdigest(),
            'exif': exif_fields(original), 'thumbnail': base64.b64encode(output.getvalue()).decode('ascii')}


def inspect_image(data):
    """Read metadata from stored bytes without computing a descriptor."""
    with open_image(data) as (original, _):
        return file_metadata(original, data, ImageOps.exif_transpose(original).convert('RGB'))


def _prepare(data, include_metadata):
    """Decode to RGB and apply EXIF rotation before model-specific resizing."""
    with open_image(data) as (original, mime):
        image = ImageOps.exif_transpose(original).convert('RGB')
        metadata = file_metadata(original, data, image) if include_metadata else None
    return image, mime, metadata


def _legacy_descriptor(image):
    """Compute the original 208-dimension colour, layout, and gradient vector."""
    pixels = np.asarray(image, dtype=np.float32) / 255
    bins = np.minimum((pixels * 4).astype(np.int32), 3)
    # 64-bin colour histogram, then a 4 x 4 colour layout on the same bins.
    color = np.bincount((16 * bins[..., 0] + 4 * bins[..., 1] + bins[..., 2]).ravel(), minlength=64)
    spatial = pixels.reshape(4, 16, 4, 16, 3).mean(axis=(1, 3)).ravel()
    gray = pixels @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    gy, gx = np.gradient(gray)
    orientation = (np.arctan2(gy, gx) % np.pi * (8 / np.pi)).astype(np.int32) % 8
    strength = np.hypot(gx, gy)
    gradients = []
    for row in (slice(0, 32), slice(32, 64)):
        for col in (slice(0, 32), slice(32, 64)):
            gradients.extend(np.bincount(orientation[row, col].ravel(),
                                         weights=strength[row, col].ravel(), minlength=8))
    layout = gray.reshape(8, 8, 8, 8).mean(axis=(1, 3)).ravel()
    layout -= layout.mean()

    def weighted(values, weight):
        return weight * values / max(float(np.linalg.norm(values)), 1e-6)

    # Each block is normalised before weighting so one block cannot dominate.
    vector = np.concatenate((weighted(np.sqrt(color), 0.68), weighted(spatial, 0.40),
                             weighted(np.asarray(gradients), 0.42), weighted(layout, 0.45)))
    return vector


def _blend(image, legacy):
    """Combine both descriptors into the 386-dimension current vector."""
    modern = unit(spatial_texture(image))
    # Concatenating sqrt-scaled parts makes the cosine score a 0.4 / 0.6
    # weighted sum of the legacy and multi-region scores.
    return normalize(np.concatenate((np.sqrt(0.40) * legacy, np.sqrt(0.60) * modern)), MODEL)


def describe(data, *, model=MODEL, include_metadata=False):
    """Extract one model's vector from image bytes, optionally with file metadata."""
    image, mime, metadata = _prepare(data, include_metadata)
    if model == RESNET_MODEL:
        feature = normalize(extract_resnet(image), model)
    else:
        image = image.resize((64, 64), Image.Resampling.LANCZOS)
        legacy = normalize(_legacy_descriptor(image), LEGACY_MODEL)
        feature = _blend(image, legacy) if model == MODEL else legacy
    return (feature, mime, metadata) if include_metadata else (feature, mime)


def describe_versions(data, *, include_resnet=False):
    """Extract enabled models after decoding once, along with file metadata."""
    image, mime, metadata = _prepare(data, True)
    classic = image.resize((64, 64), Image.Resampling.LANCZOS)
    legacy = normalize(_legacy_descriptor(classic), LEGACY_MODEL)
    embeddings = {MODEL: _blend(classic, legacy).tolist(), LEGACY_MODEL: legacy.tolist()}
    if include_resnet:
        embeddings[RESNET_MODEL] = normalize(extract_resnet(image), RESNET_MODEL).tolist()
    return embeddings, mime, metadata
