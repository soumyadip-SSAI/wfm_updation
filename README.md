# wfm_schedule_update

Updates columns of `wfm_survey_schedule` in Postgres from a CSV, matching rows on `id`. The default column is `scheduled_date`; `--columns` takes a comma-separated list.
On every row where a column changes, `updated_at` is set to the time of the update (`now()`).
Every row in one push gets the same timestamp.
It never inserts or deletes rows, and it never changes any other column. `id`, `created_at`, `updated_at` and `survey_no` are refused in `--columns`.

## Setup

```
pip install -r requirements.txt
```

Fill in `DB_HOST`, `DB_NAME`, `DB_USER` and `DB_PASSWORD` in `.env`. These are the same keys as `ris_kpi_golden_new_logic_modular/.env`.
`.env` is committed with the values empty. After filling them in, run `git update-index --skip-worktree .env` once so git ignores your local values.

## Run (from this folder)

```
python -m wfm_schedule_update                       # 1. dry run (default): read only, plan saved in output/dry_run_<ts>/
python -m wfm_schedule_update --dry-run false       # 2. push: asks you to type UPDATE, then commits
python -m wfm_schedule_update --csv other.csv       # another input file
python -m wfm_schedule_update --csv f.csv --columns scheduled_date,schedule_name,actual_survey_date,notes
```

**Dry run.** It reads the CSV and validates it: `id` must not be empty, a column that is `date` in the DB must be `YYYY-MM-DD` or empty (an empty cell becomes NULL in every column), and the same id can't appear twice with different values.
It then casts the values to the DB column types and compares them with the DB, without writing anything. It prints, per column, the cells to update and how many of them become NULL.
It also compares every other CSV column with the DB (as text, `created_at` / `updated_at` left out) and lists the ones that differ; those are only reported, never written.
It writes four files:

- `to_update.csv`: id, column, db_value, new_value, db_updated_at (one row per cell)
- `not_in_db.csv`
- `invalid_rows.csv`
- `other_columns_differ.csv`: id, column, db_value, csv_value

**Push.** It builds the same plan inside one transaction and saves `output/push_<ts>/backup_old_values.csv` (id + the columns, current DB values of the rows that change).
It then updates, column by column, only the rows whose value differs, setting the column and `updated_at = now()`. It commits only if every column's count of updated rows matches the plan exactly; otherwise it rolls back.
To undo a push: `python -m wfm_schedule_update --csv output/push_<ts>/backup_old_values.csv --columns <same columns> --dry-run false`

| Module | Role |
|---|---|
| `config.py` | `.env` loading, settings, constants |
| `source.py` | CSV reading and validation |
| `db.py` | connection, column types, read-only compare, `UPDATE` |
| `plan.py` | changed / unchanged / not-in-DB / invalid |
| `report.py` | console summary, dry-run CSVs, backup |
| `cli.py` | arguments, dry run vs push, transaction |

# wfm_schedule_insert

Inserts the rows of `06_wfm_survey_schedule_final 1.csv` that have no `id` into `wfm_survey_schedule`. Rows with an `id` are ignored, and existing rows are never changed.

It uses the same `DB_*` settings in `.env` (set them to the DIC prod database), plus `INSERT_CSV` and `SNAPSHOT_CSV`. Reading S3 needs AWS credentials (`aws configure`, `AWS_*` environment variables or an instance role).

```
python -m wfm_schedule_insert                        # 1. dry push (default): inserts, then rolls back
python -m wfm_schedule_insert --dry-run false        # 2. live push: asks you to type INSERT, then commits
python -m wfm_schedule_insert --snapshot file.csv    # use a downloaded copy instead of S3
```

**Checks (both runs).** It reads the latest table export from S3 and compares it with the CSV and the DB.

- A row whose `upc` + `survey_cycle` + `survey_phase` is already in the DB or in the S3 file is skipped, so running the live push twice does not add the rows twice.
- If none of the ids in the S3 file are in the DB, it stops: `.env` probably points to the wrong database.

**What is inserted.** Only the columns that have values in these rows are pushed. `id`, `survey_no`, `created_at` and `updated_at` are never pushed, even if the CSV has values in them: the DB sets them. Each run prints the pushed and the not pushed columns.

**Dry push.** It runs the real INSERT, so type, NOT NULL and foreign key errors show up for every bad row, and then rolls back. The rows as the DB would store them are saved in `output/insert_dry_run_<ts>/would_insert.csv`. Only here, `survey_no` is sent as a preview (max + 1, ...), so that dry runs don't use up numbers of the DB sequence.

**Live push.** All rows or none: one error rolls everything back. The inserted rows, with their new ids, are saved in `output/insert_push_<ts>/inserted_rows.csv`. To undo a push, delete those ids.

# wfm_schedule_name_update

Replaces the `<survey_no>` placeholder in `schedule_name` with the `survey_no` of the same row: `SS/020526/N/<survey_no>` becomes `SS/020526/N/3816`. It uses the `DB_*` settings in `.env` and reads everything from the DB, no CSV or S3 file.

```
python -m wfm_schedule_name_update                   # 1. dry run (default): updates, then rolls back
python -m wfm_schedule_name_update --dry-run false   # 2. live run: asks you to type UPDATE, then commits
```

- Only rows that contain the placeholder are changed: `schedule_name`, and `updated_at = now()`. Running it again changes nothing.
- It stops without writing if a row has no `survey_no`, or if two rows would get the same name.
- All rows or none: if the updated rows are not exactly the planned ones, everything is rolled back.
- The old and new names are saved in `output/name_dry_run_<ts>/would_update.csv` and `output/name_push_<ts>/backup_old_values.csv`.
