"""Plan (read only): which cells would change, which rows are already the same, which ids the DB does not have."""
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import pandas as pd
import psycopg2

from . import db
from .config import KEY_COLUMN, NEVER_UPDATED, TIMESTAMP_COLUMN, SetupError
from .source import INVALID_COLUMNS, read_updates

CHANGE_COLUMNS = [KEY_COLUMN, "column", "db_value", "new_value", "db_updated_at"]
OTHER_COLUMNS = [KEY_COLUMN, "column", "db_value", "csv_value"]
NOT_COMPARED = ("csv_row", KEY_COLUMN, "created_at", TIMESTAMP_COLUMN)   # left out of the other-columns report
UNIQUE_IN_TABLE = ("schedule_name",)    # a new value must not appear twice in the CSV


@dataclass
class Plan:
    csv_rows: int
    columns: list                                 # the columns to update
    info: dict                                    # DB type / NOT NULL of every column
    invalid: pd.DataFrame                         # CSV rows skipped (csv_row, id, reason)
    not_in_db: pd.DataFrame = None                # ids in the CSV the DB does not have (never inserted)
    changes: pd.DataFrame = None                  # one row per cell the UPDATE will change (CHANGE_COLUMNS)
    db_rows: pd.DataFrame = None                  # current DB values (id + columns) of the rows that change
    unchanged: int = 0                            # matched rows already holding the CSV values
    other_diffs: pd.DataFrame = None              # columns NOT updated where the CSV differs from the DB (info only)
    problems: list = field(default_factory=list)  # anything that blocks the push

    @property
    def ok(self):
        return not self.problems

    @property
    def changed_rows(self):
        return self.changes[KEY_COLUMN].nunique()

    def update_rows(self, column):
        """[(id, new value)] of one column for db.update; an empty value is sent as None (SQL NULL), never NaN."""
        part = self.changes[self.changes["column"] == column]
        return [(i, None if v is None or pd.isna(v) else v)
                for i, v in part[[KEY_COLUMN, "new_value"]].itertuples(index=False, name=None)]

    def count(self, column):
        return int((self.changes["column"] == column).sum())


def _is_uuid(v):
    try:
        uuid.UUID(v)
        return True
    except ValueError:
        return False


_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")


def _norm(v):
    """Comparable text for the other-columns report: '' for empty, '1' for '1.0', one form for booleans and
    timestamps (the CSV and the DB write them differently)."""
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ""
    v = str(v).strip()
    low = v.lower()
    if low in ("t", "true"):
        return "true"
    if low in ("f", "false"):
        return "false"
    if _TIMESTAMP.match(v):
        try:
            ts = pd.Timestamp(v)
            return (ts.tz_convert("UTC") if ts.tzinfo else ts).isoformat()
        except ValueError:
            return v
    try:
        number = Decimal(v)
    except InvalidOperation:
        return v
    return format(number.normalize(), "f") if number.is_finite() else v


def _other_diffs(cur, settings, info, full, columns, ids):
    """Read only: the CSV columns that are not updated, compared with the DB as text (after _norm)."""
    others = [c for c in full.columns if c not in NOT_COMPARED and c not in columns and c in info]
    empty = pd.DataFrame(columns=OTHER_COLUMNS)
    if not others or not ids:
        return empty
    current = pd.DataFrame(db.fetch_text(cur, settings.schema, settings.table, others, ids),
                           columns=[KEY_COLUMN, *others], dtype=object)
    csv = full[full[KEY_COLUMN].isin(ids)].drop_duplicates(KEY_COLUMN)
    both = csv[[KEY_COLUMN, *others]].merge(current, on=KEY_COLUMN, suffixes=("_csv", "_db"))
    parts = []
    for c in others:
        a, b = both[f"{c}_db"], both[f"{c}_csv"]
        diff = a.map(_norm) != b.map(_norm)
        if diff.any():
            parts.append(pd.DataFrame({KEY_COLUMN: both.loc[diff, KEY_COLUMN], "column": c,
                                       "db_value": a[diff], "csv_value": b[diff]}))
    return pd.concat(parts, ignore_index=True) if parts else empty


def build_plan(cur, settings, columns):
    bad = [c for c in columns if c in NEVER_UPDATED]
    if bad:
        raise SetupError(f"--columns {bad}: these columns are never updated by this tool")
    info = db.column_info(cur, settings.schema, settings.table, columns)
    date_columns = [c for c in columns if info[c]["type"] == "date"]
    valid, invalid, full = read_updates(settings.input_csv, columns, date_columns)
    plan = Plan(csv_rows=len(full), columns=list(columns), info=info, invalid=invalid)

    # A non-uuid id would make the whole statement fail on the cast: skip those rows instead
    if info[KEY_COLUMN]["type"] == "uuid":
        bad = ~valid[KEY_COLUMN].map(_is_uuid)
        if bad.any():
            rows = valid[bad].assign(reason=f"{KEY_COLUMN} is not a uuid")[INVALID_COLUMNS]
            plan.invalid = pd.concat([plan.invalid, rows], ignore_index=True)
            valid = valid[~bad]

    names = [KEY_COLUMN, "found", "db_updated_at"]
    for c in columns:
        names += [f"{c}__db", f"{c}__new", f"{c}__changed"]
    rows = list(valid[[KEY_COLUMN, *columns]].itertuples(index=False, name=None))
    try:
        result = pd.DataFrame(db.compare(cur, settings.schema, settings.table, info, columns, rows),
                              columns=names, dtype=object)
    except psycopg2.Error as e:
        cur.connection.rollback()
        plan.problems.append(f"Values rejected by the DB: {str(e).strip()}")
        plan.not_in_db = pd.DataFrame(columns=[KEY_COLUMN])
        plan.changes = pd.DataFrame(columns=CHANGE_COLUMNS)
        plan.db_rows = pd.DataFrame(columns=[KEY_COLUMN, *columns])
        plan.other_diffs = pd.DataFrame(columns=OTHER_COLUMNS)
        return plan

    result["found"] = result["found"].astype(bool)
    found = result[result["found"]].copy()
    plan.not_in_db = result.loc[~result["found"], [KEY_COLUMN]].reset_index(drop=True)

    parts, any_change = [], pd.Series(False, index=found.index)
    for c in columns:
        changed = found[f"{c}__changed"].fillna(False).astype(bool)
        any_change |= changed
        parts.append(pd.DataFrame({KEY_COLUMN: found.loc[changed, KEY_COLUMN], "column": c,
                                   "db_value": found.loc[changed, f"{c}__db"],
                                   "new_value": found.loc[changed, f"{c}__new"],
                                   "db_updated_at": found.loc[changed, "db_updated_at"]}))
    plan.changes = pd.concat(parts, ignore_index=True)[CHANGE_COLUMNS]
    plan.db_rows = (found.loc[any_change, [KEY_COLUMN, *[f"{c}__db" for c in columns]]]
                    .rename(columns={f"{c}__db": c for c in columns}).reset_index(drop=True))
    plan.unchanged = int((~any_change).sum())

    dup = found[KEY_COLUMN].duplicated(keep=False)
    if dup.any():
        plan.problems.append(f"{found.loc[dup, KEY_COLUMN].nunique()} id(s) match more than one DB row: "
                             f"{found.loc[dup, KEY_COLUMN].unique()[:10].tolist()}")
    for c in columns:
        part = plan.changes[plan.changes["column"] == c]
        if info[c]["not_null"] and part["new_value"].isna().any():
            plan.problems.append(f"{c} is NOT NULL in the DB but empty for {int(part['new_value'].isna().sum())} "
                                 f"row(s) to update")
        if c in UNIQUE_IN_TABLE:
            values = valid[c].dropna()
            if values.duplicated().any():
                plan.problems.append(f"{c}: {int(values.duplicated().sum())} value(s) appear more than once in "
                                     f"the CSV: {values[values.duplicated()].unique()[:5].tolist()}")

    plan.other_diffs = _other_diffs(cur, settings, info, full, columns, found[KEY_COLUMN].unique().tolist())
    return plan
