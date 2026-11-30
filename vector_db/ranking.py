"""Deterministic Top-K ranking shared by every node and the coordinator.

Images are ranked by descending cosine score. Equal scores fall back to the
record key (the part after the shard prefix) and finally the full identifier,
so a result never depends on shard placement or on the node that answered.
"""

from heapq import nsmallest

import numpy as np


def ranking_key(record):
    """Sort key for one ``{'id': ..., 'score': ...}`` candidate.

    Negating the score puts the best match first. The identifier prefix is
    ``s<shard>``, so splitting it off makes ties compare by record key only.
    """
    image_id = record['id']
    return -record['score'], image_id.split('-', 1)[1], image_id


def rank_batches(batches, query, limit):
    """Score rows with ``id`` and float32 ``vector`` fields, keeping the best matches.

    ``batches`` is an iterator of row lists so a node can stream large result
    sets without materialising them. When a batch is larger than ``limit``,
    ``numpy.partition`` finds the cutoff score and drops everything below it;
    scores on the cutoff are kept so the global tie-break can still decide.
    """
    top, scored = [], 0
    for batch in batches:
        buffers = b''.join(row['vector'] for row in batch)
        matrix = np.frombuffer(buffers, dtype='<f4').reshape(-1, query.size)
        scores = np.clip(np.einsum('ij,j->i', matrix, query), -1, 1)

        if scores.size > limit:
            boundary = scores.size - limit
            cutoff = np.partition(scores, boundary)[boundary]
            # Keep cutoff ties until the deterministic global tie-break is applied.
            indices = np.flatnonzero(scores >= cutoff)
        else:
            indices = range(scores.size)

        top.extend({'id': batch[index]['id'], 'score': float(scores[index])} for index in indices)
        top = nsmallest(limit, top, key=ranking_key)
        scored += len(batch)
    return top, scored
