"""SS/020526/N/<survey_no> -> SS/020526/N/3816, for every row that still has the placeholder.

Everything comes from the DB. The UPDATE runs in one transaction, then is rolled back (dry run) or committed (live run).
"""
import argparse
import sys

import pandas as pd
from psycopg2 import sql

from wfm_schedule_update.config import SetupError, get_settings
from wfm_schedule_update.db import connect
from wfm_schedule_update.report import LINE, _run_dir

PLACEHOLDER = "<survey_no>"
COLUMNS = ["id", "upc", "survey_no", "old_schedule_name", "new_schedule_name", "old_updated_at"]
SAMPLE_ROWS = 10


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m wfm_schedule_name_update",
                                description=f"Replace {PLACEHOLDER} in schedule_name with the survey_no of the row")
    p.add_argument("--dry-run", choices=["true", "false"], default="true",
                   help="true: update and roll back, false: update and commit (default: true)")
    return p.parse_args(argv)


def read_plan(cur, table):
    """Rows with the placeholder, with the name each one will get (None when survey_no is empty)."""
    cur.execute(sql.SQL(
        "SELECT id::text, upc::text, survey_no::text, schedule_name, "
        "replace(schedule_name, %(p)s, nullif(trim(survey_no::text), '')), updated_at::text "
        "FROM {} WHERE position(%(p)s in schedule_name) > 0 ORDER BY survey_no, id").format(table), {"p": PLACEHOLDER})
    return pd.DataFrame(cur.fetchall(), columns=COLUMNS, dtype=object)


def find_problems(cur, table, plan):
    problems = []
    no_number = plan["new_schedule_name"].isna()
    if no_number.any():
        problems.append(f"{no_number.sum():,} rows have no survey_no: {plan.loc[no_number, 'id'].tolist()[:10]}")
    names = plan["new_schedule_name"].dropna()
    if names.duplicated().any():
        problems.append(f"Several rows would get the same name: {names[names.duplicated()].unique().tolist()[:10]}")
    cur.execute(sql.SQL("SELECT schedule_name FROM {} WHERE schedule_name = ANY(%s)").format(table), (names.tolist(),))
    taken = [name for name, in cur.fetchall()]
    if taken:
        problems.append(f"Other rows already have these names: {taken[:10]}")
    return problems


def update(cur, table):
    """{id: schedule_name as stored}. updated_at = now() on the changed rows, as in wfm_schedule_update."""
    cur.execute(sql.SQL(
        "UPDATE {} SET schedule_name = replace(schedule_name, %(p)s, trim(survey_no::text)), updated_at = now() "
        "WHERE position(%(p)s in schedule_name) > 0 RETURNING id::text, schedule_name").format(table),
        {"p": PLACEHOLDER})
    return dict(cur.fetchall())


def run(conn, settings, dry_run):
    table = sql.SQL("{}.{}").format(sql.Identifier(settings.schema), sql.Identifier(settings.table))
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(*) FROM {}").format(table))
        total = cur.fetchone()[0]
        plan = read_plan(cur, table)
        print(f"\n{LINE}\n{settings.schema}.{settings.table}.schedule_name: {PLACEHOLDER} -> survey_no\n{LINE}")
        print(f"Rows in the table:       {total:,}")
        print(f"  without placeholder:   {total - len(plan):,}   (not touched)")
        print(f"  TO UPDATE:             {len(plan):,}")
        if plan.empty:
            print(f"\nNothing to update: no schedule_name contains {PLACEHOLDER}.")
            return 0
        sample = plan if len(plan) <= 2 * SAMPLE_ROWS else pd.concat([plan.head(SAMPLE_ROWS), plan.tail(SAMPLE_ROWS)])
        print(f"\nFirst and last rows:\n{sample[COLUMNS[1:5]].fillna('').to_string(index=False)}")

        problems = find_problems(cur, table, plan)
        for p in problems:
            print(f"\n!! {p}")
        if problems:
            print("\nNothing was written. Fix the !! problems first.")
            return 1

        if not dry_run:
            conn.rollback()     # no transaction stays open while waiting for the answer
            answer = input(f"\nType UPDATE to change schedule_name on {len(plan):,} rows of {settings.describe()} "
                           f"(anything else aborts): ")
            if answer.strip() != "UPDATE":
                print("Aborted - the DB is unchanged.")
                return 1

        out = _run_dir("name_dry_run" if dry_run else "name_push")
        path = out / ("would_update.csv" if dry_run else "backup_old_values.csv")
        plan.to_csv(path, index=False, encoding="utf-8")        # before the UPDATE: no push without its backup

        stored = update(cur, table)
        if stored != dict(zip(plan["id"], plan["new_schedule_name"])):
            conn.rollback()
            print(f"\n!! The updated rows are not the planned ones ({len(stored):,} updated, {len(plan):,} planned; the "
                  f"table changed meanwhile?) - rolled back, the DB is unchanged. Run the dry run again.")
            return 1
        if dry_run:
            conn.rollback()
        else:
            conn.commit()

    print(f"\nAll rows, old and new name: {path}\n{LINE}")
    print(f"DRY RUN done - {len(stored):,} rows updated without errors, then rolled back. Nothing is saved in the DB.\n"
          f"Check the file, then run with --dry-run false." if dry_run else
          f"UPDATED schedule_name on {len(stored):,} rows. Committed.")
    return 0


def main(argv=None):
    args = parse_args(argv)
    dry_run = args.dry_run == "true"
    conn = None
    try:
        settings = get_settings()
        print(f"{'DRY RUN - the update is rolled back' if dry_run else 'LIVE RUN - the DB will be changed'}\n"
              f"DB: {settings.describe()}")
        conn = connect(settings)
        return run(conn, settings, dry_run)
    except SetupError as e:
        print(f"!! {e}")
        return 2
    finally:
        if conn is not None:
            conn.close()        # anything not committed is rolled back


if __name__ == "__main__":
    sys.exit(main())
