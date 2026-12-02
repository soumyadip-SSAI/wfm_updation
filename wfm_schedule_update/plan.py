"""Plan (read only): which rows would change, which are already the same, which ids the DB does not have."""
import uuid
from dataclasses import dataclass, field

import pandas as pd
import psycopg2

from . import db
from .config import KEY_COLUMN, UPDATE_COLUMN
from .source import INVALID_COLUMNS, read_updates

CHANGE_COLUMNS = [KEY_COLUMN, "db_value", "new_value", "db_updated_at"]


@dataclass
class Plan:
    csv_rows: int
    info: dict                                   # DB type / NOT NULL of id and scheduled_date
    invalid: pd.DataFrame                        # CSV rows skipped (csv_row, id, scheduled_date, reason)
    not_in_db: pd.DataFrame = None               # ids in the CSV the DB does not have (never inserted)
    changes: pd.DataFrame = None                 # id, db_value, new_value: the rows the UPDATE will change
    unchanged: int = 0                           # rows already holding the CSV value
    problems: list = field(default_factory=list)  # anything that blocks the push

    @property
    def ok(self):
        return not self.problems

    def update_rows(self):
        """[(id, new value)] for db.update; an empty value is sent as None (SQL NULL), never NaN."""
        return [(i, None if v is None or pd.isna(v) else v)
                for i, v in self.changes[[KEY_COLUMN, "new_value"]].itertuples(index=False, name=None)]


def _is_uuid(v):
    try:
        uuid.UUID(v)
        return True
    except ValueError:
        return False


def build_plan(cur, settings):
    info = db.column_info(cur, settings.schema, settings.table)
    valid, invalid = read_updates(settings.input_csv)
    plan = Plan(csv_rows=len(valid) + len(invalid), info=info, invalid=invalid)

    # A non-uuid id would make the whole statement fail on the cast: skip those rows instead
    if info[KEY_COLUMN]["type"] == "uuid":
        bad = ~valid[KEY_COLUMN].map(_is_uuid)
        if bad.any():
            rows = valid[bad].assign(reason=f"{KEY_COLUMN} is not a uuid")[INVALID_COLUMNS]
            plan.invalid = pd.concat([plan.invalid, rows], ignore_index=True)
            valid = valid[~bad]

    rows = list(valid[[KEY_COLUMN, UPDATE_COLUMN]].itertuples(index=False, name=None))
    try:
        result = pd.DataFrame(db.compare(cur, settings.schema, settings.table, info, rows),
                              columns=[KEY_COLUMN, "found", "db_value", "new_value", "changed", "db_updated_at"],
                              dtype=object)
    except psycopg2.Error as e:
        cur.connection.rollback()
        plan.problems.append(f"Values rejected by the DB: {str(e).strip()}")
        plan.not_in_db = pd.DataFrame(columns=[KEY_COLUMN, UPDATE_COLUMN])
        plan.changes = pd.DataFrame(columns=CHANGE_COLUMNS)
        return plan

    result["found"] = result["found"].astype(bool)
    result["changed"] = result["changed"].fillna(False).astype(bool)
    found = result[result["found"]]
    plan.not_in_db = (result.loc[~result["found"], [KEY_COLUMN, "new_value"]]
                      .rename(columns={"new_value": UPDATE_COLUMN}).reset_index(drop=True))
    plan.changes = found.loc[found["changed"], CHANGE_COLUMNS].reset_index(drop=True)
    plan.unchanged = int((~found["changed"]).sum())

    dup = found[KEY_COLUMN].duplicated(keep=False)
    if dup.any():
        plan.problems.append(f"{found.loc[dup, KEY_COLUMN].nunique()} id(s) match more than one DB row: "
                             f"{found.loc[dup, KEY_COLUMN].unique()[:10].tolist()}")
    if info[UPDATE_COLUMN]["not_null"] and plan.changes["new_value"].isna().any():
        plan.problems.append(f"{UPDATE_COLUMN} is NOT NULL in the DB but empty for "
                             f"{int(plan.changes['new_value'].isna().sum())} row(s) to update")
    return plan
