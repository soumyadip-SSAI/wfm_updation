"""Entry point: check the rows, INSERT them in one transaction, then roll back (dry run) or commit (live run)."""
import argparse
import os
import sys

import pandas as pd

from wfm_schedule_update.config import SetupError, get_settings, load_env
from wfm_schedule_update.db import connect
from wfm_schedule_update.report import LINE, _run_dir

from . import db
from .source import DB_COLUMNS, DEFAULT_INSERT_CSV, MATCH_COLUMNS, keys_of, read_insert_csv, read_snapshot

SHOW = [*MATCH_COLUMNS, "scheduled_date", "actual_survey_date", "survey_no", "schedule_name"]


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m wfm_schedule_insert",
                                description="Insert the CSV rows without an id into wfm_survey_schedule")
    p.add_argument("--dry-run", choices=["true", "false"], default="true",
                   help="true: insert and roll back, false: insert and commit (default: true)")
    p.add_argument("--csv", help="file with the rows to insert (default: INSERT_CSV from .env)")
    p.add_argument("--snapshot", help="latest table export, s3:// URI or local file (default: SNAPSHOT_CSV from .env)")
    return p.parse_args(argv)


def _table(rows, columns):
    return pd.DataFrame(rows).reindex(columns=columns).fillna("").to_string(index=False)


def check_rows(new, info, snapshot, existing):
    """(rows to insert, skipped rows with a reason, problems that block the run)."""
    problems = []
    unknown = [c for c in new.columns if c not in info and c != "csv_row" and new[c].ne("").any()]
    if unknown:
        problems.append(f"The table has no columns {unknown}, but the CSV has values in them")
    incomplete = new[new[list(MATCH_COLUMNS)].eq("").any(axis=1)]
    if len(incomplete):
        problems.append(f"Empty {' / '.join(MATCH_COLUMNS)} on CSV lines {incomplete['csv_row'].tolist()}")
    keys = pd.Series(keys_of(new), index=new.index, dtype=object)
    repeated = keys.duplicated(keep=False)
    if repeated.any():
        problems.append(f"Same {' + '.join(MATCH_COLUMNS)} more than once on CSV lines "
                        f"{new.loc[repeated, 'csv_row'].tolist()}")

    in_snapshot = dict(zip(keys_of(snapshot), snapshot["id"]))
    reason = keys.map(lambda k: f"already in the DB (id {existing[k]})" if k in existing else
                      f"already in the S3 file (id {in_snapshot[k]})" if k in in_snapshot else "")
    return new[reason.eq("")], new.assign(reason=reason)[reason.ne("")], problems


def run(conn, settings, snapshot_location, dry_run):
    new, with_id = read_insert_csv(settings.input_csv)
    snapshot, location, modified = read_snapshot(snapshot_location)
    if new.empty:
        print("Nothing to insert: every row of the CSV has an id.")
        return 0

    data = new.drop(columns=["csv_row", *DB_COLUMNS], errors="ignore")
    pushed = [c for c in data.columns if data[c].ne("").any()]
    empty = [c for c in data.columns if c not in pushed]
    new = new[["csv_row", *pushed]]

    with conn.cursor() as cur:
        info = db.column_info(cur, settings)
        snapshot_in_db = db.count_ids(cur, settings, snapshot["id"].tolist())
        to_insert, skipped, problems = check_rows(new, info, snapshot,
                                                  db.existing_keys(cur, settings, new["upc"].tolist()))
        if snapshot_in_db == 0:
            problems.append("None of the ids in the S3 file are in this DB. Is .env pointing to the right database?")

        print(f"\n{LINE}\n{settings.input_csv}  ->  {settings.schema}.{settings.table}\n{LINE}")
        print(f"Latest table (S3):     {location}\n"
              f"                       {len(snapshot):,} rows, last modified {modified:%Y-%m-%d %H:%M %Z}")
        print(f"  ids also in the DB:  {snapshot_in_db:,} of {len(snapshot):,}   "
              f"(the DB has {db.count_rows(cur, settings):,} rows)")
        print(f"CSV rows with an id:   {len(with_id):,}   (ignored; {with_id['id'].isin(snapshot['id']).sum():,} "
              f"of them are in the S3 file)")
        print(f"CSV rows without id:   {len(new):,}")
        print(f"  already exist:       {len(skipped):,}   (skipped)")
        print(f"  TO INSERT:           {len(to_insert):,}")
        print(f"\nColumns pushed ({len(pushed)}): {', '.join(pushed)}")
        print(f"Not pushed, set by the DB: {', '.join(DB_COLUMNS)}")
        print(f"Not pushed, empty in these rows ({len(empty)}): {', '.join(empty)}")
        if len(skipped):
            print(f"\nSkipped:\n{_table(skipped, ['csv_row', *MATCH_COLUMNS, 'reason'])}")
        for p in problems:
            print(f"\n!! {p}")
        if problems:
            print("\nNothing was written. Fix the !! problems first.")
            return 1
        if to_insert.empty:
            print("\nNothing to insert: every row is already there.")
            return 0

        rows = to_insert.to_dict("records")
        if not dry_run:
            conn.rollback()     # no transaction stays open while waiting for the answer
            print(f"\nRows to insert:\n{_table(rows, ['csv_row', *SHOW])}")
            answer = input(f"\nType INSERT to add {len(rows):,} rows to {settings.describe()} (anything else aborts): ")
            if answer.strip() != "INSERT":
                print("Aborted - the DB is unchanged.")
                return 1
            added = set(keys_of(to_insert)) & set(db.existing_keys(cur, settings, to_insert["upc"].tolist()))
            if added:
                print(f"!! {len(added)} of these rows were added by someone else meanwhile. Nothing was written, "
                      f"run the dry run again.")
                return 1

        inserted, errors = db.insert(cur, settings, info, rows, dry_run)
        if errors or len(inserted) != len(rows):
            conn.rollback()
            for csv_row, error in errors:
                print(f"\n!! CSV line {csv_row}: {error}")
            print(f"\n!! {len(inserted):,} of {len(rows):,} rows could be inserted - rolled back, the DB is unchanged.")
            return 1

        out = _run_dir("insert_dry_run" if dry_run else "insert_push")
        path = out / ("would_insert.csv" if dry_run else "inserted_rows.csv")
        result = pd.DataFrame(inserted)
        if dry_run:
            result["id"] = ""   # the live run generates other ids
        result.to_csv(path, index=False, encoding="utf-8")      # before the commit: no push without its record
        if dry_run:
            conn.rollback()
        else:
            conn.commit()

    print(f"\nRows as stored by the DB{' (survey_no is a preview)' if dry_run else ''}:\n{_table(inserted, SHOW)}")
    unset = [c for c in DB_COLUMNS if any(c in r and r[c] is None for r in inserted)]
    if unset:
        print(f"\n!! The DB did not fill {unset}: these columns are NULL in the rows above.")
    if any("<survey_no>" in (r.get("schedule_name") or "") for r in inserted) and "schedule_name" in snapshot:
        same = snapshot["schedule_name"].str.contains("<survey_no>", regex=False).sum()
        print(f"\nNote: schedule_name holds the literal text <survey_no>, as {same:,} of {len(snapshot):,} rows in the "
              f"S3 file do.")
    print(f"\nAll columns: {path}\n{LINE}")
    print(f"DRY RUN done - {len(inserted):,} rows inserted without errors, then rolled back. Nothing is saved in the DB.\n"
          f"Check the file, then run with --dry-run false." if dry_run else
          f"INSERTED {len(inserted):,} rows. Committed.")
    return 0


def main(argv=None):
    args = parse_args(argv)
    dry_run = args.dry_run == "true"
    load_env()
    conn = None
    try:
        settings = get_settings(args.csv or os.environ.get("INSERT_CSV") or DEFAULT_INSERT_CSV)
        print(f"{'DRY RUN - the insert is rolled back' if dry_run else 'LIVE RUN - the DB will be changed'}\n"
              f"DB: {settings.describe()}")
        conn = connect(settings)
        return run(conn, settings, args.snapshot, dry_run)
    except SetupError as e:
        print(f"!! {e}")
        return 2
    finally:
        if conn is not None:
            conn.close()        # anything not committed is rolled back


if __name__ == "__main__":
    sys.exit(main())
