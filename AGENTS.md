# Repository Guidelines

## Project Structure

Place each module in the package that owns its responsibility. Group related modules in a subpackage as a responsibility grows. Keep shared primitives such as `errors.py` and `ranking.py` at the `vector_db/` root.

| Location | Responsibility |
| --- | --- |
| `run.py` | CLI entry point and process lifecycle |
| `vector_db/cluster/` | Request validation, coordination of imports and searches, and shard routing |
| `vector_db/storage/` | Node-local SQLite access. Use `schema.py` for migrations, `queries.py` for SQL shared by browse and search, and `writes.py` for writes shared by normal operations and migrations. |
| `vector_db/images/` | Image decoding, feature extraction, EXIF metadata, and demo data |
| `vector_db/network/` | HTTP request handling, transport, and the storage-node client |
| `web/` | HTML and styles, with browser code organized by page or concern in `web/js/` |
| `tests/` | Automated tests |

See [docs/architecture.md](docs/architecture.md) for the project structure, request flow, database E-R diagrams, and table definitions.

## Moving or Renaming Modules

1. Update imports in application code, entry points, tests, and benchmark scripts. Check paths derived from `__file__` so packaged modules can still locate project assets such as `demo_photos/`.
2. Verify existing CLI commands, HTTP contracts, and database behavior after a structure-only change.
3. Update the module paths and responsibilities in [docs/architecture.md](docs/architecture.md). Search active source and documentation for stale paths, then run the relevant checks below.

## Architecture and Database Documentation

- In the same change, update [docs/architecture.md](docs/architecture.md) whenever you change module responsibilities, process boundaries, public or internal APIs, request flows, sharding or routing rules, or the database schema.
- For database changes, update the table and column definitions, keys, constraints, indexes, migration notes, and E-R diagrams wherever affected. Check the diagrams and data dictionary against the catalog DDL in `vector_db/cluster/catalog.py` and the storage DDL and migrations in `vector_db/storage/schema.py`. Distinguish SQLite foreign keys from application-managed relationships and document any cross-database references.
- Update [README.md](README.md) in the same change when setup, usage, or user-facing behavior changes. Before finishing, check that documentation links and the affected architecture sections match the implementation.

## Setup and Development

- Use Python 3.11 and install dependencies with `python -m pip install -r requirements.txt`. See [README.md](README.md#启动) for Windows startup and Conda setup.
- Run `python run.py launch` and open `http://127.0.0.1:8760/`. On Windows, `start.cmd` handles Conda setup and opens the browser. Add `--seed` or `--seed-photos` to import demo data.
- Pass `--data-dir` with a scratch path when testing migrations or seeding a separate cluster. The default hybrid cluster uses `.data/hybrid/`. Keep generated SQLite files and migration backups out of commits.

## Coding Style

- Use four spaces in Python, `snake_case` for functions and variables, and `PascalCase` for classes. Start modules with a short docstring stating their responsibility. Document the invariant where a helper's correctness depends on one.
- Use two spaces and `camelCase` in JavaScript. Keep browser routing and event wiring in `web/js/main.js`, DOM helpers in `dom.js`, API access in `api.js`, and shared state in `state.js`. After a data mutation, use the existing `data-changed` event to refresh affected views.
- Keep API field names consistent across backend and browser code. Preserve the Chinese UI copy when editing surrounding markup or behavior.

## Testing

For backend and package changes, run `python -m unittest discover -s tests -v`. Name Python test files `test_*.py` and methods `test_*`. Follow `tests/test_database.py` for temporary SQLite databases, in-memory HTTP requests, and migration rollback checks.

When changing feature extraction, ranking, or module paths used by the benchmark, run `python benchmark_vectors.py`.

When changing browser JavaScript, syntax-check the ES modules with the following command.

```powershell
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object {
  Get-Content $_.FullName -Encoding UTF8 -Raw | node --input-type=module --check
}
```

When changes affect startup, asset paths, HTTP routing, or UI workflows, use `python run.py launch` with a scratch data directory for a four-process smoke test. Check that moved demo assets load. For routing or search changes, exercise image search, vector search, serial and parallel scheduling, and the record detail dialog.

## Commits and Pull Requests

Use a short imperative commit subject. In the pull request, describe the behavior change and verification, link any related issue, and include screenshots for visible UI changes. Call out changes to the database schema or migration behavior.
