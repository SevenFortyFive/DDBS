"""Multi-region visual descriptor used by the ``spatial-texture-v2`` model.

All functions operate on the 64 x 64 RGB image produced by
:func:`vector_db.images.features._prepare`. Soft binning (splitting one value between
neighbouring bins) avoids discontinuities at hue and gradient boundaries, and
each feature block is unit-normalised before it is weighted, so no single block
can dominate the descriptor.
"""

import numpy as np


SIZE = 64
SPATIAL_DIMENSION = 178
LUMA = np.array([0.299, 0.587, 0.114], dtype=np.float32)


def unit(vector, axis=None):
    """Scale a vector (or each row of a matrix) to unit length."""
    norm = np.linalg.norm(vector, axis=axis, keepdims=True)
    return vector / np.maximum(norm, 1e-6)


def color_histograms(image, gray):
    """Return hue and neutral-luminance histograms for the whole image and halves.

    Counts use soft bins so a pixel contributes to two neighbouring buckets.
    The two half-image histograms are down-weighted so the full-image colour
    distribution stays dominant.
    """
    hsv = np.asarray(image.convert('HSV'), dtype=np.float32) / 255
    hue, saturation, value = hsv.transpose(2, 0, 1)
    chroma = np.clip((saturation - 0.08) / 0.32, 0, 1) * np.minimum(value * 6, 1)
    hue_position = hue * 8
    hue_floor = np.floor(hue_position).astype(np.int32)
    hue_fraction = hue_position - hue_floor
    low, high = np.percentile(gray, (8, 92))
    luminance = np.clip((gray - low) / (high - low), 0, 1) if high - low >= 0.15 else gray
    # Soft bins avoid discontinuities across hue and luminance bucket boundaries.
    luminance_position = luminance * 3
    luminance_floor = np.floor(luminance_position).astype(np.int32)
    luminance_fraction = luminance_position - luminance_floor
    histograms = []
    for rows in (slice(None), slice(0, 32), slice(32, 64)):
        def count(indices, weights, bins):
            return np.bincount(indices[rows].ravel(), weights=weights[rows].ravel(), minlength=bins)

        hue_hist = count(hue_floor % 8, chroma * (1 - hue_fraction), 8)
        hue_hist += count((hue_floor + 1) % 8, chroma * hue_fraction, 8)
        neutral = 1 - chroma
        luma_hist = count(luminance_floor, neutral * (1 - luminance_fraction), 4)
        luma_hist += count(np.minimum(luminance_floor + 1, 3), neutral * luminance_fraction, 4)
        histograms.append(unit(np.sqrt(np.concatenate((hue_hist, luma_hist)))))
    return np.concatenate((histograms[0], *[histogram * 0.63 for histogram in histograms[1:]]))


def gradient_histograms(gy, gx, strength):
    """Return a global and a horizontally mirrored 4 x 4 gradient histogram."""
    positions = (np.arctan2(gy, gx) % np.pi) * (8 / np.pi)
    lower = np.floor(positions).astype(np.int32)
    fraction = positions - lower
    indices = np.arange(SIZE, dtype=np.int32) // 16
    cells = (indices[:, None] * 4 + indices[None, :]) * 8
    weights = strength.ravel()
    first = np.bincount((cells + lower % 8).ravel(), weights=weights * (1 - fraction.ravel()), minlength=128)
    second = np.bincount((cells + (lower + 1) % 8).ravel(), weights=weights * fraction.ravel(), minlength=128)
    histogram = (first + second).reshape(4, 4, 8)
    # Pool a cell with its mirrored counterpart, reversing gradient-bin order.
    reverse = (-np.arange(8)) % 8
    mirrored = histogram[:, ::-1, :][:, :, reverse]
    symmetric = histogram + mirrored
    global_hist = np.sqrt(symmetric.sum(axis=(0, 1)))
    local_hist = np.sqrt(symmetric[:, :2, :])
    return global_hist, unit(local_hist, axis=-1).ravel()


def texture_histograms(gray):
    """Histogram of local-binary-pattern codes for the image and its two halves."""
    center = gray[1:-1, 1:-1]
    offsets = ((-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1))
    neighbors = np.stack([gray[1 + dy:SIZE - 1 + dy, 1 + dx:SIZE - 1 + dx] >= center
                          for dy, dx in offsets])
    transitions = np.count_nonzero(neighbors != np.roll(neighbors, 1, axis=0), axis=0)
    codes = np.where(transitions <= 2, neighbors.sum(axis=0), 9)
    return np.concatenate([unit(np.sqrt(np.bincount(region.ravel(), minlength=10)))
                           for region in (codes, codes[:31], codes[31:])])


def mirrored_grid(values, cells):
    """Average each grid cell with its horizontal mirror and keep the left half."""
    step = SIZE // cells
    grid = values.reshape(cells, step, cells, step).mean(axis=(1, 3))
    return ((grid + grid[:, ::-1]) * 0.5)[:, :cells // 2].ravel()


def spatial_texture(image):
    """Build the 178-component colour, gradient, texture, and layout descriptor.

    The six blocks are weighted before concatenation: colour histograms carry
    the most weight, followed by local gradients and the intensity layout.
    """
    pixels = np.asarray(image, dtype=np.float32) / 255
    gray = pixels @ LUMA
    gy, gx = np.gradient(gray)
    strength = np.hypot(gy, gx)
    global_gradients, local_gradients = gradient_histograms(gy, gx, strength)
    layout = mirrored_grid(gray, 8)
    texture = texture_histograms(gray)
    edge_density = np.sqrt(mirrored_grid(strength, 4))
    blocks = (color_histograms(image, gray), global_gradients, local_gradients,
              texture, layout - layout.mean(), edge_density)
    weights = (0.36, 0.06, 0.22, 0.11, 0.17, 0.08)
    return np.concatenate([np.sqrt(weight) * unit(block) for weight, block in zip(weights, blocks)])
