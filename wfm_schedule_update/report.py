"""Print the plan and save it (dry run) / the old values as a backup (live run) under output/."""
from datetime import datetime

from .config import KEY_COLUMN, OUTPUT_DIR, SAMPLE_ROWS, TIMESTAMP_COLUMN, UPDATE_COLUMN

LINE = "=" * 100


def print_plan(plan, settings):
    print(f"\n{LINE}\n{settings.input_csv}  ->  {settings.schema}.{settings.table}.{UPDATE_COLUMN}  "
          f"(matched on {KEY_COLUMN})\n{LINE}")
    info = plan.info
    print(f"DB types: {KEY_COLUMN} {info[KEY_COLUMN]['type']}, {UPDATE_COLUMN} {info[UPDATE_COLUMN]['type']}"
          f"{' NOT NULL' if info[UPDATE_COLUMN]['not_null'] else ''}, {TIMESTAMP_COLUMN} "
          f"{info[TIMESTAMP_COLUMN]['type']} (set to the time of the update on the updated rows)")
    print(f"CSV rows:            {plan.csv_rows:,}")
    print(f"  skipped (invalid): {len(plan.invalid):,}")
    print(f"  id not in DB:      {len(plan.not_in_db):,}   (never inserted)")
    print(f"  already the same:  {plan.unchanged:,}")
    print(f"  TO UPDATE:         {len(plan.changes):,}")

    if not plan.invalid.empty:
        print(f"\n!! Skipped CSV rows (first {SAMPLE_ROWS}):\n{plan.invalid.head(SAMPLE_ROWS).to_string(index=False)}")
    if not plan.not_in_db.empty:
        print(f"\n!! ids not found in the DB (first {SAMPLE_ROWS}):\n"
              f"{plan.not_in_db.head(SAMPLE_ROWS).to_string(index=False)}")
    if not plan.changes.empty:
        print(f"\nRows to UPDATE (first {SAMPLE_ROWS}):\n{plan.changes.head(SAMPLE_ROWS).to_string(index=False)}")
    for p in plan.problems:
        print(f"\n!! {p}")


def _run_dir(kind):
    path = OUTPUT_DIR / f"{kind}_{datetime.now():%Y%m%d_%H%M%S}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_plan(plan):
    """Dry run: the full plan as CSVs."""
    out = _run_dir("dry_run")
    plan.changes.to_csv(out / "to_update.csv", index=False)
    plan.not_in_db.to_csv(out / "not_in_db.csv", index=False)
    plan.invalid.to_csv(out / "invalid_rows.csv", index=False)
    print(f"\nFull plan saved in {out}\n  to_update.csv (id, db_value, new_value, db_updated_at), not_in_db.csv, "
          f"invalid_rows.csv")
    return out


def save_backup(plan):
    """Live run, before the UPDATE: the current DB values in the input format (id, scheduled_date).
    To undo the push:  python -m wfm_schedule_update --csv <this file> --dry-run false"""
    out = _run_dir("push")
    plan.changes.to_csv(out / "applied_changes.csv", index=False)
    backup = out / "backup_old_values.csv"
    plan.changes[[KEY_COLUMN, "db_value"]].rename(columns={"db_value": UPDATE_COLUMN}).to_csv(backup, index=False)
    print(f"\nBackup of the current DB values: {backup}")
    return backup
