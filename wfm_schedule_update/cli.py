"""Entry point: plan (always), then either stop (dry run) or UPDATE in one transaction (live run)."""
import argparse
import sys

from . import db
from .config import UPDATE_COLUMNS, SetupError, get_settings
from .plan import build_plan
from .report import LINE, print_plan, save_backup, save_plan

DRY_RUN = True          # default; --dry-run false to write


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m wfm_schedule_update",
                                description="Update columns of wfm_survey_schedule from a CSV, matched on id")
    p.add_argument("--dry-run", choices=["true", "false"], default=None,
                   help=f"true: report only, false: write to the DB (default: {str(DRY_RUN).lower()})")
    p.add_argument("--csv", help="input CSV (default: INPUT_CSV from .env)")
    p.add_argument("--columns", default=",".join(UPDATE_COLUMNS),
                   help=f"comma-separated columns to update (default: {','.join(UPDATE_COLUMNS)})")
    p.add_argument("--yes", action="store_true", help="live run without the confirmation prompt")
    return p.parse_args(argv)


def _confirm(n, columns):
    answer = input(f"\nType UPDATE to change {', '.join(columns)} on {n:,} rows (anything else aborts): ")
    return answer.strip() == "UPDATE"


def main(argv=None):
    args = parse_args(argv)
    columns = list(dict.fromkeys(c.strip() for c in args.columns.split(",") if c.strip()))
    if not columns:
        print("!! --columns is empty")
        return 2
    dry_run = DRY_RUN if args.dry_run is None else args.dry_run == "true"
    try:
        settings = get_settings(args.csv)
    except SetupError as e:
        print(f"!! {e}")
        return 2

    print(f"{'DRY RUN - nothing is written to the DB' if dry_run else 'LIVE RUN - the DB will be changed'}\n"
          f"DB: {settings.describe()}")

    conn = db.connect(settings)
    try:
        with conn.cursor() as cur:
            try:
                plan = build_plan(cur, settings, columns)
            except SetupError as e:
                print(f"!! {e}")
                return 2
            print_plan(plan, settings)
            print(f"\n{LINE}")

            if dry_run:
                save_plan(plan)
                conn.rollback()
                print("DRY RUN done - nothing written." + (" Fix the !! problems first." if not plan.ok else
                                                           " Run with --dry-run false to write."))
                return 0 if plan.ok else 1

            if not plan.ok:
                conn.rollback()
                print("Not written: fix the !! problems above. The DB is unchanged.")
                return 1
            if plan.changes.empty:
                conn.rollback()
                print("Nothing to update - every matched row already has the CSV value.")
                return 0

            save_backup(plan)
            if not args.yes and not _confirm(plan.changed_rows, plan.columns):
                conn.rollback()
                print("Aborted - the DB is unchanged.")
                return 1

            # Same transaction as the plan; every column's count must match exactly, else nothing is kept
            for column in plan.columns:
                expected = plan.count(column)
                if not expected:
                    continue
                updated = db.update(cur, settings.schema, settings.table, plan.info, column, plan.update_rows(column))
                if updated != expected:
                    conn.rollback()
                    print(f"!! {column}: updated {updated:,} rows but the plan had {expected:,} (the table changed "
                          f"meanwhile?) - rolled back, the DB is unchanged. Run the dry run again.")
                    return 1
                print(f"  {column}: {updated:,} rows")
            updated_at = db.now_text(cur, plan.info)
            conn.commit()
            print(f"UPDATED {plan.changed_rows:,} rows ({len(plan.changes):,} cells, updated_at = {updated_at}). "
                  f"Committed.")
            return 0
    except Exception:
        conn.rollback()
        print("!! Error - rolled back, the DB is unchanged.")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
