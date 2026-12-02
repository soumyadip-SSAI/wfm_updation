# wfm_schedule_update

Updates `wfm_survey_schedule.scheduled_date` in Postgres from `wfm_survey_schedule.csv`, matching rows on `id`.
On every row whose `scheduled_date` changes, `updated_at` is set to the time of the update (`now()`).
Every row in one push gets the same timestamp.
It never inserts or deletes rows, and it never changes any other column.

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
```

**Dry run.** It reads the CSV and validates it: `id` must not be empty, `scheduled_date` must be `YYYY-MM-DD` or empty (empty becomes NULL), and the same id can't appear twice with different dates.
It then casts the values to the DB column types and compares them with the DB, without writing anything.
It writes three files:

- `to_update.csv`: id, db_value, new_value, db_updated_at
- `not_in_db.csv`
- `invalid_rows.csv`

**Push.** It builds the same plan inside one transaction and saves `output/push_<ts>/backup_old_values.csv`.
It then updates only the rows whose value differs, setting `scheduled_date` and `updated_at = now()`. It commits only if the number of updated rows matches the plan exactly; otherwise it rolls back.
To undo a push: `python -m wfm_schedule_update --csv output/push_<ts>/backup_old_values.csv --dry-run false`

| Module | Role |
|---|---|
| `config.py` | `.env` loading, settings, constants |
| `source.py` | CSV reading and validation |
| `db.py` | connection, column types, read-only compare, `UPDATE` |
| `plan.py` | changed / unchanged / not-in-DB / invalid |
| `report.py` | console summary, dry-run CSVs, backup |
| `cli.py` | arguments, dry run vs push, transaction |
