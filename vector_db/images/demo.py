"""Demo data: reproducible synthetic images and the bundled photo manifest.

Synthetic pictures are generated from a fixed seed so the same record ids are
produced on every machine, which makes the sharding experiments repeatable.
The photo manifest describes the Wikimedia Commons case library, including the
credit and license shown in the UI for each reference image.
"""

import base64
import json
import random
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import cos, pi, sin
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from PIL import Image, ImageDraw


# Dataset name, partition count, seed count, and original seed count.
# The original range still identifies examples in older database directories.
DATASETS = (('Flowers', 1, 3, 12), ('Coast', 1, 3, 12), ('General', 3, 12, 60))
THEMES = ('花卉', '海岸', '城市')
PHOTO_DIR = Path(__file__).resolve().parents[2] / 'demo_photos'


def record_key(dataset, token):
    return uuid5(NAMESPACE_URL, f'{dataset}/{token}').hex


def synthetic_token(dataset, index):
    return uuid5(NAMESPACE_URL, f'demo/{dataset}/{index}')


def photo_token(item):
    return uuid5(NAMESPACE_URL, f'demo/photo/{item["source"]}')


def picture(theme, seed):
    rng = random.Random(seed)
    width, height = 420, 300
    backgrounds = {'花卉': (37, 65, 45), '海岸': (87, 144, 170), '城市': (98, 91, 133)}
    base = list(backgrounds[theme])
    image = Image.new('RGB', (width, height))
    draw = ImageDraw.Draw(image)
    shift = rng.randint(-17, 17)
    for y in range(height):
        color = tuple(max(0, min(255, channel + shift + int(26 * (1 - y / height)))) for channel in base)
        draw.line((0, y, width, y), fill=color)
    if theme == '花卉':
        x, y = rng.randint(159, 260), rng.randint(102, 157)
        draw.line((x, y, x - 23, 300), fill=(128, 168, 88), width=9)
        draw.ellipse((x - 91, 206, x - 19, 229), fill=(109, 150, 70))
        draw.ellipse((x - 21, 239, x + 49, 263), fill=(92, 140, 69))
        colors = ((245, 159, 105), (223, 96, 133), (244, 187, 103), (225, 134, 170))
        color = colors[seed % len(colors)]
        for petal in range(7):
            theta = petal * 2 * pi / 7 + seed * 0.14
            px, py = x + cos(theta) * 55, y + sin(theta) * 55
            draw.ellipse((px - 35, py - 43, px + 35, py + 43), fill=color)
        draw.ellipse((x - 28, y - 28, x + 28, y + 28), fill=(255, 211, 105))
        for _ in range(32):
            px, py = x + rng.randint(-17, 17), y + rng.randint(-17, 17)
            draw.ellipse((px, py, px + 3, py + 3), fill=(130, 84, 60))
    elif theme == '海岸':
        sun = rng.randint(72, 349)
        draw.ellipse((sun - 36, 38, sun + 36, 110), fill=(255, 219, 154))
        for index, color in enumerate(((46, 117, 146), (45, 139, 157), (64, 157, 162), (117, 192, 182), (221, 188, 139))):
            line = 124 + index * 32
            points = [(x, line + sin(x / 67 + index + seed) * (2 + index)) for x in range(0, width + 1, 5)]
            draw.polygon([*points, (width, height), (0, height)], fill=color)
    else:
        draw.ellipse((258, 25, 345, 112), fill=(238, 184, 162))
        for x in range(-12, width, 38):
            upper = rng.randint(80, 208)
            draw.rectangle((x, upper, x + 32, height), fill=(43 + seed % 25, 37, 67))
            for y in range(upper + 12, height - 20, 14):
                for dx in (7, 20):
                    if rng.random() < 0.58:
                        draw.rectangle((x + dx, y, x + dx + 5, y + 7), fill=(230, 181, 136))
    out = BytesIO()
    image.save(out, format='JPEG', quality=88)
    return base64.b64encode(out.getvalue()).decode('ascii')


def dataset_files(name, count):
    for index in range(count):
        theme = THEMES[0] if name == 'Flowers' else THEMES[1] if name == 'Coast' else THEMES[index % 3]
        seed = index + (100 if name == 'General' else 0)
        yield {'filename': f'{name.lower()}-{index + 1:02}.jpg', 'category': theme,
               'image': picture(theme, seed), 'request_id': str(synthetic_token(name, index))}


def photo_manifest():
    return json.loads((PHOTO_DIR / 'manifest.json').read_text(encoding='utf-8'))


def photo_files(manifest):
    for group in manifest['categories']:
        for item in group['references']:
            name = item['filename']
            yield {'filename': f'{item["name"]}.jpg', 'category': group['category'],
                   'image': base64.b64encode((PHOTO_DIR / name).read_bytes()).decode('ascii'),
                   'request_id': str(photo_token(item))}


@lru_cache(maxsize=1)
def _examples():
    examples = {record_key(dataset, synthetic_token(dataset, index)):
                {'kind': 'synthetic', 'dataset': dataset}
                for dataset, _, count, original_count in DATASETS
                for index in range(max(count, original_count))}
    try:
        manifest = photo_manifest()
    except FileNotFoundError:
        return examples
    dataset = manifest['dataset']
    for group in manifest['categories']:
        for photo in group['references']:
            examples[record_key(dataset, photo_token(photo))] = {
                **photo, 'kind': 'photo', 'dataset': dataset, 'category': group['category'],
            }
    return examples


@lru_cache(maxsize=128)
def _photo_hash(filename):
    return sha256((PHOTO_DIR / filename).read_bytes()).hexdigest()


def example_info(image_id, digest):
    example = _examples().get(image_id.partition('-')[2])
    if example and example['kind'] == 'photo':
        try:
            if _photo_hash(example['filename']) != digest:
                return None
        except FileNotFoundError:
            return None
    return example
