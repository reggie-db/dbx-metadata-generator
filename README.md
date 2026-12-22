# dbx-metadata-generator

Generate confidence-scored Unity Catalog table, view, and column comment proposals from schema metadata and ephemeral random samples.

The Databricks notebook:

- accepts include and exclude selectors for catalogs, schemas, tables, and glob patterns;
- discovers accessible Unity Catalog relations through `system.information_schema`;
- captures existing descriptions, column metadata, owners, and tags;
- samples a small number of rows at random without persisting or printing them;
- asks an open-weight Databricks model to summarize each sample without reproducing raw records;
- emits timestamped JSON progress logs for discovery, scanning, model calls, and CSV export;
- builds `TABLE_CONTEXTS` and `PROPOSED_CHANGES` dictionaries;
- writes a timestamped, editable CSV of table and column comment proposals.
- suggests certification candidates for human review, without approving certification.

The separate `apply_metadata_csv` notebook validates an edited proposal CSV, checks for metadata
that changed after export, and applies comments only where `proposed_write` is true. A separate
`certified` approval can assign the native certification tag to a table or view. This keeps generation
and mutation in separate runs so the CSV can be downloaded, edited, and uploaded before approval.

The default analysis endpoint is `databricks-qwen35-122b-a10b`, with configurable fallbacks. Change it in the notebook settings or job parameters when the endpoint is unavailable in a workspace.

## Fresh Databricks Git folder

For an existing installation, cloning into a new folder may be easier than updating notebooks
and helper files individually. Keep the old folder unchanged until the new workflow is confirmed.
Create a new Databricks Git folder using `https://github.com/reggie-db/dbx-metadata-generator.git`,
select `main`, then open `notebooks/semantic_metadata_generator`. Edit its first `CONFIG` cell and
run on serverless compute. Keep the **Settings source** dropdown set to `cell`.

If Git access is unavailable, import the entire repository ZIP into a new folder instead.
Both setup methods must include `src`; importing only the notebooks is insufficient.

## Manual Databricks upload

This is the recommended setup when Databricks CLI access is not available.

1. [Download the repository as a ZIP file](https://github.com/reggie-db/dbx-metadata-generator/archive/refs/heads/main.zip).
2. In Databricks, open **Workspace** and navigate to the folder where the notebook should be installed.
3. Select **Import**, choose the downloaded ZIP file, and import it as an archive.
4. Open `notebooks/semantic_metadata_generator` from the imported folder.
5. Connect the notebook to serverless compute.
6. Edit the standalone first cell's `CONFIG` dictionary: set `include` to a narrow catalog, schema, table/view, or pattern. Optionally set `output_directory` to a Workspace or Unity Catalog Volume path.
7. Run all cells and follow the timestamped progress messages in the notebook output.
8. Download the generated CSV, edit `proposed_write` and `new_metadata`, then upload it to a Workspace or Volume path.
9. Open `notebooks/apply_metadata_csv`, set `csv_path` to the uploaded file, and run all cells.

Import the repository ZIP rather than only the `.ipynb` file. The notebook loads helper modules from the included `src` directory.

The user running the generator needs access to the selected Unity Catalog tables and the configured model endpoint. The user running the apply notebook also needs permission to modify the selected tables' metadata.

## CSV review format

Each row represents one description target. `metadata_path` is readable in spreadsheet tools:

- `catalog.schema.table.[DESCRIPTION]` represents the table description;
- `catalog.schema.table.column` represents a column description.

The separate `catalog_name`, `schema_name`, `table_name`, and `column_name` fields are authoritative,
so names containing dots do not depend on parsing `metadata_path`.

Edit these fields during review:

- `proposed_write`: set to `true` to apply the row or `false` to skip it;
- `new_metadata`: the description to write; leave it blank with `proposed_write=true` to clear the description.
- `certified`: on a relation-description row only, set to `yes` or `true` to certify the table/view.
  Blank, `no`, and `false` leave certification unchanged; they never remove or deprecate it.

Certification fields on relation-description rows:

| Field | Meaning |
| --- | --- |
| `suggested_certified` | Model recommendation for steward review; never an approval |
| `certification_confidence` | Model confidence in that recommendation, not a quality score |
| `certification_rationale` | Evidence and remaining review considerations |
| `current_certification_status` | Existing native status, blank when untagged, or `unknown` if tags could not be read |
| `certified` | Human approval, initially blank regardless of model confidence |

Comment and certification approvals are independent: `proposed_write=false, certified=yes`
certifies without changing the description. Column-description rows cannot approve certification.
Older exports without these fields remain supported as comment-only CSVs.

The CSV also includes `confidence`, `current_metadata`, model action and rationale, column data type and
nullability, model endpoint, and generation timestamp. By default, the apply notebook
stops before making any changes if live metadata no longer matches `current_metadata`. Set
`allow_stale_metadata=true` only when that overwrite is intentional.

## Selector syntax

Selectors accept `*`, `?`, character groups, and SQL-style `%` wildcards.

| Selector | Matches |
| --- | --- |
| `main` | Every table in catalog `main` |
| `main.sales` | Every table in `main.sales` |
| `main.sales.orders` | One exact table |
| `prod*.sales?.order%` | A three-part pattern |

An empty include list means all visible relations. Exclusions always win. The notebook excludes `system.*.*` and `__databricks_internal.*.*` by default.
It also excludes relation names beginning with `__` or `event_log_`, which are commonly hidden pipeline implementation objects rather than user-facing tables.

Selectors are not restricted to a particular catalog. They can select any visible, supported Unity
Catalog relation in this workspace, including another catalog or multiple catalogs. Discovery reflects
visibility, not permission to edit. Comment writes and tag assignment still require their respective
privileges. Start with one exact target when expanding scope.

Use several entries in the first cell's `include` list to combine catalogs in one run:

```python
"include": ["CATALOG_A.SCHEMA_A.VIEW_A", "CATALOG_B.SCHEMA_B.VIEW_B"],
"views_only": True,
"max_tables": 2,
```

Replace every placeholder with an actual identifier, including the catalog spelling shown in
Catalog Explorer. This first check selects one exact view from each catalog. After reviewing it,
use `CATALOG_A.SCHEMA_A` and `CATALOG_B.SCHEMA_B` for schema-wide selection, or `CATALOG_A` and
`CATALOG_B` for catalog-wide selection. Includes are combined; exclusions still win.
`max_tables` is a single cap across all selected catalogs, not a per-catalog limit. Discovery is
sorted by catalog, schema, and relation name, so a small cap can fill before later catalogs are
reached. Increase the cap deliberately when broadening scope; `0` removes the cap. The exported
CSV retains each target's catalog, and the apply notebook uses fully qualified identifiers, so
one reviewed CSV can contain changes from multiple catalogs.

## Data handling

Raw sample rows exist only in notebook-process memory while a summary request is made. They are not written to tables, volumes, files, logs, notebook output, `TABLE_CONTEXTS`, or `PROPOSED_CHANGES`. The model prompt explicitly instructs the model not to reproduce unique identifiers, personal data, secrets, or complete rows.

The model still receives sampled values. Review workspace governance requirements before scanning sensitive tables, and use include/exclude selectors to constrain scope.

## Automated deployment

Use an explicitly configured Databricks CLI profile:

```bash
databricks bundle validate --strict --target dev --profile MY-PROFILE
databricks bundle deploy --target dev --profile MY-PROFILE
databricks bundle run metadata_generator_test --target dev --profile MY-PROFILE
```

The included test job analyzes `samples.nyctaxi.trips` and writes a proposal CSV without applying metadata changes.

## Run the notebook directly

Both notebooks start with a standalone, editable `CONFIG` cell containing Python lists, booleans,
numbers, and strings. Imports, logging, Spark calls, and execution live in subsequent cells.
Edit that cell, then run all cells.

The **Settings source** dropdown defaults to `cell`: existing scope or model widgets are ignored,
so stale widget values do not override edits to `CONFIG`. To retain widget-based operation or run
parameterized Jobs, explicitly select `widgets` or pass `configuration_source=widgets` as a notebook
task parameter. The included test Job supplies this parameter.

For example, edit these entries in the generator's first cell:

```python
"include": ["YOUR_CATALOG.YOUR_SCHEMA"],
"views_only": True,
"max_tables": 10,
"suggest_certification": True,
```

Important defaults:

- `include=[]`: scan all visible, supported tables up to `max_tables`;
- `output_directory=""`: write to `/Workspace/Users/<current-user>/dbx-metadata`; set a Workspace or `/Volumes/...` directory to override it;
- `max_tables=25` and `sample_rows=8`: bound cost and runtime;
- `include_views=false` and `views_only=false`: scan managed, external, and foreign tables only;
- `views_only=true`: scan ordinary views only, even if `include_views=false`;
- `include_views=true` with `views_only=false`: retain the broader table, view, materialized-view, streaming-table, and metric-view discovery mode;
- `min_proposed_confidence=0.85`: minimum confidence for the initial `proposed_write=true` recommendation;
- `suggest_certification=true`: request a certification-candidate recommendation with each relation proposal;
- `log_level=INFO`: emit progress events; use `WARNING` or `ERROR` for quieter runs.

The generated filename has the form `metadata_proposals_YYYYMMDDTHHMMSSZ.csv`. The generator never applies comments.

## Views runbook

The original defaults exclude views during discovery. Existing imports can opt in with
`include_views=true` and an exact view selector. The updated notebook adds `views_only=true`
to keep base tables out of a views run, including when the selector covers a whole schema.
Existing tables-only runs keep their defaults.

### Generate and review

1. Import the updated repository ZIP, including `src`, or update the existing Git folder.
2. Open `notebooks/semantic_metadata_generator` and edit these first-cell `CONFIG` entries:

   | Setting | Value |
   | --- | --- |
   | `include` | `["YOUR_CATALOG.YOUR_SCHEMA.YOUR_VIEW"]` |
   | `views_only` | `True` |
   | `max_tables` | `1` for the first run; this limit counts relations, including views |
   | `sample_rows` | `8`, or `0` for schema-and-existing-metadata-only proposals |
   | `output_directory` | A writable Workspace or Volume directory, or blank for your home |

   `views_only` takes precedence over `include_views`. For a later schema-wide run, set
   `include` to `["YOUR_CATALOG.YOUR_SCHEMA"]` and increase `max_tables`.
3. Run all cells. Confirm discovery reports `supported_types=["VIEW"]`, selection contains
   the intended view, and the final summary has `scan_error_count=0` and a nonempty CSV.
   A zero-selection warning points to selectors, visibility, and view settings.
4. Download the CSV. The existing `table_name` field also identifies a view; no CSV format
   change is required. Review `new_metadata` and every `proposed_write` flag before applying.
   Confidence can initially select rows; set unwanted rows to `false`.

The generator samples the view's output rather than writing to its source tables. If
`TABLESAMPLE` fails during query creation or execution, the notebook tries a bounded
fractional sample of the projected relation. That fallback may return no rows; schema-only
generation is supported. A row limit bounds returned data, not the cost of executing a
complex view. Sampling errors are reported in `scan_error_count`; they do not establish
that view comments are unsupported.

### Apply and verify

1. Use Databricks SQL or Databricks Runtime 16.1+ for view-column comments.
2. Run as the view owner, with access to its catalog and schema. Generation also needs
   permission to select the view and query the configured model.
3. Upload the edited CSV and run `notebooks/apply_metadata_csv` with that `csv_path`.
   Keep `allow_stale_metadata=false` unless overwriting changed comments is intentional.
4. Check `applied_count`, `error_count=0`, and the view and column comments in Catalog
   Explorer. The apply notebook reads each comment back immediately after writing it.

The existing `COMMENT ON TABLE` syntax accepts a view name. `COMMENT ON COLUMN` accepts
a view-column name. Neither statement replaces the view, changes its query, or writes
comments to the underlying tables.

**Limits:** `views_only=true` selects ordinary `VIEW` relations, not materialized or metric
views or streaming tables. The legacy `include_views=true` mode still discovers those
additional relation types, but this runbook does not validate their query or apply behavior.
For a view defined `WITH SCHEMA EVOLUTION`, Databricks can repopulate column comments from
the view query on the next reference. Do not treat immediate readback as a persistence
guarantee for those views. A later view replacement can also discard manually set metadata.

References:
- [Databricks COMMENT ON: supported relations, permissions, runtime requirements, and schema evolution](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-ddl-comment)
- [Databricks information_schema.tables: relation types](https://docs.databricks.com/aws/en/sql/language-manual/information-schema/tables)

## Certification review and apply

The model suggests candidates using the metadata context; it cannot validate organizational
quality standards. Review the rationale and the asset itself before setting `certified=yes`.
Recommendations for deprecated assets are suppressed.

The apply notebook uses the native `system.certification_status=certified` system-governed tag
with `SET TAG ON TABLE`, which accepts table and view names. It never creates a lookalike custom
`certified` tag, removes certification, or overrides deprecation. Already-certified approvals
are verified without reassigning the tag.

Certification requires Databricks SQL or Runtime 16.1+, **ASSIGN** on the
`system.certification_status` governed tag, plus object ownership or **APPLY TAG** on the
object with **USE CATALOG** and **USE SCHEMA** on its parents. These permissions are separate
from permission to update comments.

Before any writes, the notebook reads current certification for every approved relation.
An unreadable or unknown status, existing deprecation, or stale status stops preflight.
`allow_stale_metadata=true` never permits overriding deprecated or unknown live statuses.
Tag-assignment permissions are enforced by Databricks when the statement executes.

Results include separate comment and certification statuses. A permission error or failed
readback is reported as an error, including when a comment was written before certification
failed. The notebooks do not provide automatic rollback or metadata time-travel snapshots.
Retain the review CSV as the before/after record; restore comments or tag status explicitly
after reviewing a partial run. Certification is a discovery/trust signal, not an access-control rule.

References:
- [Flag data as certified or deprecated](https://docs.databricks.com/aws/en/data-governance/unity-catalog/certify-deprecate-data)
- [SET TAG syntax and permissions](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-syntax-ddl-set-tag)

## Apply an edited CSV

Open `notebooks/apply_metadata_csv.ipynb` and edit its standalone first-cell `CONFIG`:

- `csv_path`: required path to the uploaded edited CSV;
- `allow_stale_metadata=false`: stop before applying anything when a selected target changed after export;
- `log_level=INFO`: progress verbosity.

The apply notebook validates the full CSV and preflights every selected target before issuing DDL.
It verifies each applied comment and certification afterward. A row is ignored only when both
`proposed_write` and `certified` are false or blank.

## Local checks

The selector library uses only the Python standard library:

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m py_compile src/dbx_metadata_generator/*.py
```

The notebook contract test parses the Jupyter file and compiles every Python code cell.
