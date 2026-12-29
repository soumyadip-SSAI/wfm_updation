"""Print the plan and save it (dry run) / the old values as a backup (live run) under output/."""
from datetime import datetime

from .config import KEY_COLUMN, OUTPUT_DIR, SAMPLE_ROWS, TIMESTAMP_COLUMN

LINE = "=" * 100


def print_plan(plan, settings):
    columns = ", ".join(plan.columns)
    print(f"\n{LINE}\n{settings.input_csv}  ->  {settings.schema}.{settings.table}  columns: {columns}  "
          f"(matched on {KEY_COLUMN})\n{LINE}")
    info = plan.info
    types = ", ".join(f"{c} {info[c]['type']}{' NOT NULL' if info[c]['not_null'] else ''}"
                      for c in (KEY_COLUMN, *plan.columns))
    print(f"DB types: {types}; {TIMESTAMP_COLUMN} {info[TIMESTAMP_COLUMN]['type']} (set to the time of the update "
          f"on the updated rows)")
    print(f"CSV rows:            {plan.csv_rows:,}")
    print(f"  skipped (invalid): {len(plan.invalid):,}")
    print(f"  id not in DB:      {len(plan.not_in_db):,}   (never inserted)")
    print(f"  already the same:  {plan.unchanged:,}")
    print(f"  ROWS TO UPDATE:    {plan.changed_rows:,}")
    print(f"\n  {'column':<24}{'cells to update':>16}{'of which -> NULL':>18}")
    for c in plan.columns:
        part = plan.changes[plan.changes["column"] == c]
        print(f"  {c:<24}{len(part):>16,}{int(part['new_value'].isna().sum()):>18,}")

    if not plan.invalid.empty:
        print(f"\n!! Skipped CSV rows (first {SAMPLE_ROWS}):\n{plan.invalid.head(SAMPLE_ROWS).to_string(index=False)}")
    if not plan.not_in_db.empty:
        print(f"\n!! ids not found in the DB (first {SAMPLE_ROWS}):\n"
              f"{plan.not_in_db.head(SAMPLE_ROWS).to_string(index=False)}")
    for c in plan.columns:
        part = plan.changes[plan.changes["column"] == c]
        if not part.empty:
            print(f"\n{c}: cells to UPDATE (first {SAMPLE_ROWS}):\n"
                  f"{part.drop(columns='column').head(SAMPLE_ROWS).to_string(index=False, max_colwidth=60)}")

    if plan.other_diffs is not None and not plan.other_diffs.empty:
        counts = plan.other_diffs.groupby("column", sort=False)[KEY_COLUMN].count()
        print(f"\nNOT updated (not in --columns) but the CSV differs from the DB - information only:")
        for c, n in counts.items():
            sample = plan.other_diffs[plan.other_diffs["column"] == c].head(2)
            pairs = "; ".join(f"db {d!r} csv {v!r}" for d, v in zip(sample["db_value"], sample["csv_value"]))
            print(f"  {c:<26}{n:>7,} rows   e.g. {pairs[:150]}")
    else:
        print("\nEvery other CSV column already equals the DB (created_at / updated_at not compared).")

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
    plan.other_diffs.to_csv(out / "other_columns_differ.csv", index=False)
    print(f"\nFull plan saved in {out}\n  to_update.csv (id, column, db_value, new_value, db_updated_at), "
          f"not_in_db.csv, invalid_rows.csv, other_columns_differ.csv")
    return out


def save_backup(plan):
    """Live run, before the UPDATE: the current DB values of the changed rows in the input format (id + columns).
    To undo the push:  python -m wfm_schedule_update --csv <this file> --columns <same> --dry-run false"""
    out = _run_dir("push")
    plan.changes.to_csv(out / "applied_changes.csv", index=False)
    backup = out / "backup_old_values.csv"
    plan.db_rows.to_csv(backup, index=False)
    print(f"\nBackup of the current DB values: {backup}\n  undo: python -m wfm_schedule_update --csv "
          f"\"{backup}\" --columns {','.join(plan.columns)} --dry-run false")
    return backup
