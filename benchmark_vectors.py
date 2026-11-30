"""Compare feature quality on the bundled photos and measure the Top-K kernel."""
from argparse import ArgumentParser
from heapq import nsmallest
from io import BytesIO
from statistics import median
from time import perf_counter

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from vector_db.images.demo import PHOTO_DIR, photo_manifest
from vector_db.images.features import DIMENSION, LEGACY_MODEL, MODEL, RESNET_MODEL, describe
from vector_db.ranking import rank_batches, ranking_key


def augment(raw, kind):
    with Image.open(BytesIO(raw)) as original:
        image = ImageOps.exif_transpose(original).convert('RGB')
    width, height = image.size
    if kind == 'darkened':
        image = ImageEnhance.Brightness(image).enhance(0.62)
    elif kind == 'cropped':
        image = image.crop((width * 0.11, height * 0.08, width * 0.89, height * 0.91))
    elif kind == 'muted_blurred':
        image = ImageEnhance.Color(image).enhance(0.28).filter(ImageFilter.GaussianBlur(1.2))
    elif kind == 'mirrored':
        image = ImageOps.mirror(image)
    buffer = BytesIO()
    image.save(buffer, format='JPEG', quality=70)
    return buffer.getvalue()


def evaluate_features(models):
    groups = photo_manifest()['categories']
    queries = [(PHOTO_DIR / group['query']['filename']).read_bytes() for group in groups]
    references = [(PHOTO_DIR / item['filename']).read_bytes() for group in groups for item in group['references']]
    labels = np.repeat(np.arange(len(groups)), [len(group['references']) for group in groups])
    query_labels = np.arange(len(groups))
    transforms = ('darkened', 'cropped', 'muted_blurred', 'mirrored')
    modified = [augment(raw, kind) for kind in transforms for raw in references]
    correct_sources = np.tile(np.arange(len(references)), len(transforms))

    for model in models:
        start = perf_counter()
        gallery = np.stack([describe(raw, model=model)[0] for raw in references])
        prepare_ms = (perf_counter() - start) * 1000 / len(references)
        probes = np.stack([describe(raw, model=model)[0] for raw in queries + modified])
        # Use the same einsum kernel as vector_db.ranking so the benchmark
        # measures the production code path instead of BLAS matmul.
        scores = np.einsum('ij,kj->ik', probes, gallery)
        ranking = np.argsort(-scores, axis=1, kind='stable')
        external = (labels[ranking[:len(queries), :8]] == query_labels[:, None]).sum(axis=1)
        top1 = (ranking[len(queries):, 0] == correct_sources).reshape(len(transforms), -1).sum(axis=1)
        top8 = (ranking[len(queries):, :8] == correct_sources[:, None]).any(axis=1).sum()
        print(f'{model}: category hits@8 {external.sum()}/{8 * len(queries)} {external.tolist()}, '
              f'source hits@1 {top1.sum()}/{len(modified)} {dict(zip(transforms, top1.tolist()))}, '
              f'source hits@8 {top8}/{len(modified)}, feature mean {prepare_ms:.2f} ms')


def baseline_rank(batches, query, limit):
    top = []
    for batch in batches:
        matrix = np.frombuffer(b''.join(row['vector'] for row in batch), dtype='<f4').reshape(-1, query.size)
        scores = np.clip(np.einsum('ij,j->i', matrix, query), -1, 1)
        top.extend({'id': row['id'], 'score': float(score)} for row, score in zip(batch, scores))
        top = nsmallest(limit, top, key=ranking_key)
    return top


def evaluate_top_k():
    rng = np.random.default_rng(20261128)
    vectors = rng.standard_normal((50_000, DIMENSION), dtype=np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    rows = [{'id': f's{1 + index % 3:02}-{index:032x}', 'vector': vector.tobytes()}
            for index, vector in enumerate(vectors)]
    batches = [rows[index:index + 512] for index in range(0, len(rows), 512)]
    query, k = vectors[0], 20
    assert baseline_rank(batches, query, k) == rank_batches(batches, query, k)[0]

    before, after = [], []
    for _ in range(7):
        start = perf_counter()
        baseline_rank(batches, query, k)
        baseline_finished = perf_counter()
        rank_batches(batches, query, k)
        before.append((baseline_finished - start) * 1000)
        after.append((perf_counter() - baseline_finished) * 1000)
    print(f'Top-{k} on {len(rows):,} x {DIMENSION}, identical ordering, median of 7 runs: '
          f'{median(before):.2f} ms -> {median(after):.2f} ms')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--resnet', action='store_true', help='include the pretrained CPU ResNet-18 descriptor')
    args = parser.parse_args()
    models = (LEGACY_MODEL, MODEL, RESNET_MODEL) if args.resnet else (LEGACY_MODEL, MODEL)
    evaluate_features(models)
    evaluate_top_k()
