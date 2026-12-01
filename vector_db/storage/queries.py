"""SQL fragments for node-local record reads.

``storage.py`` owns connections and transactions; this module only describes
which columns and predicates make up a record summary. Keeping the SQL here
means the query shape can be reviewed without reading transaction code.
"""

from ..images.capture import CAPTURE_COLUMNS, NUMBERS


CAPTURE_SELECT = ', '.join(f'c.{name}' for name in CAPTURE_COLUMNS)
FILE_JOIN = 'JOIN image_files f ON f.image_id = i.id'
CAPTURE_JOIN = 'JOIN image_capture c ON c.image_id = i.id'
CAMERA_JOIN = 'LEFT JOIN cameras cam ON cam.id = c.camera_id'
LENS_JOIN = 'LEFT JOIN lenses lens ON lens.id = c.lens_id'
CAPTURE_JOINS = f'{CAPTURE_JOIN} {CAMERA_JOIN} {LENS_JOIN}'
TAXONOMY_JOINS = ('JOIN datasets d ON d.id = i.dataset_id '
                  'JOIN categories cat ON cat.id = i.category_id')
CARD_FIELDS = 'i.id, i.filename, cat.name AS category, d.name AS dataset'
CARD_FROM = f'images i {TAXONOMY_JOINS}'

# Columns used for full summaries. The aliases must
# match the keys consumed by Storage._summary.
SUMMARY_FIELDS = f'''
    {CARD_FIELDS}, i.shard, i.created_at, i.updated_at, i.revision,
    f.mime, f.size, f.width, f.height, f.sha256, {CAPTURE_SELECT},
    c.source AS capture_source,
    cam.make AS camera_make, cam.model AS camera_model,
    lens.make AS lens_make, lens.model AS lens_model,
    (SELECT json_group_array(name) FROM (SELECT t.name FROM image_tags it
        JOIN tags t ON t.id = it.tag_id WHERE it.image_id = i.id ORDER BY t.name)) AS tags_json
'''
SUMMARY_FROM = f'{CARD_FROM} {FILE_JOIN} {CAPTURE_JOINS}'

CAPTURE_TEXT_FILTERS = (
    ('camera_make', 'cam.make', CAMERA_JOIN),
    ('camera_model', 'cam.model', CAMERA_JOIN),
    ('lens_make', 'lens.make', LENS_JOIN),
    ('lens_model', 'lens.model', LENS_JOIN),
)
CAPTURE_DATE_FILTERS = (('captured_from', '>='), ('captured_to', '<='))


def build_where(filters):
    """Build the ``WHERE`` clause, its parameters, and any joins a filter needs.

    Returns ``(where, parameters, joins)`` where both ``where`` and ``joins``
    are empty strings when no filter is active. Values are always bound as
    parameters; only column names and fixed SQL operators are interpolated.
    """
    clauses, parameters = [], []
    needs_capture = needs_file = False
    equipment_joins = {}

    def add(clause, value):
        clauses.append(clause)
        parameters.append(value)

    if filters.get('dataset') is not None:
        add('i.dataset_id = (SELECT id FROM datasets WHERE name = ?)', filters['dataset'])
    if filters.get('category') is not None:
        add('i.category_id = (SELECT id FROM categories WHERE name = ?)', filters['category'])

    if tags := filters.get('tags'):
        placeholders = ', '.join('?' for _ in tags)
        clauses.append(f'''i.id IN (SELECT it.image_id FROM image_tags it JOIN tags t ON t.id = it.tag_id
            WHERE t.name IN ({placeholders}) GROUP BY it.image_id HAVING count(*) = ?)''')
        parameters.extend((*tags, len(tags)))

    shards = filters.get('shards')
    if shards is not None:
        if len(shards) == 1:
            add('i.shard = ?', shards[0])
        elif shards:
            placeholders = ', '.join('?' for _ in shards)
            clauses.append(f'i.shard IN ({placeholders})')
            parameters.extend(shards)
        else:
            clauses.append('0')

    if 'name_contains' in filters:
        add('instr(lower(i.filename), lower(?)) > 0', filters['name_contains'])

    for field, column, join in CAPTURE_TEXT_FILTERS:
        if field in filters:
            add(f'{column} = ? COLLATE NOCASE', filters[field])
            needs_capture = True
            equipment_joins[join] = None

    for field, operator in CAPTURE_DATE_FILTERS:
        if field in filters:
            value = filters[field]
            # Dates are inclusive: the upper bound covers the whole local day.
            add(f'c.captured_at {operator} ?', value + 'T23:59:59.999999' if field == 'captured_to' else value)
            needs_capture = True

    if 'capture_source' in filters:
        add('c.source = ?', filters['capture_source'])
        needs_capture = True

    if 'mime' in filters:
        add('f.mime = ?', filters['mime'])
        needs_file = True

    if 'orientation' in filters:
        clauses.append("""CASE WHEN f.width > f.height THEN 'landscape'
            WHEN f.width < f.height THEN 'portrait'
            WHEN f.width = f.height THEN 'square' END = ?""")
        parameters.append(filters['orientation'])
        needs_file = True

    for field in NUMBERS:
        for bound, operator in (('min', '>='), ('max', '<=')):
            key = f'{field}_{bound}'
            if key in filters:
                add(f'c.{field} {operator} ?', filters[key])
                needs_capture = True

    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    joins = []
    if needs_file:
        joins.append(FILE_JOIN)
    if needs_capture:
        joins.extend((CAPTURE_JOIN, *equipment_joins))
    return where, parameters, ''.join(f' {join}' for join in joins)
