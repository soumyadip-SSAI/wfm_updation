"""Read the modified CSV: only id + scheduled_date, validated before anything touches the DB."""
from datetime import datetime

import pandas as pd

from .config import DATE_FORMAT, KEY_COLUMN, UPDATE_COLUMN, SetupError

INVALID_COLUMNS = ["csv_row", KEY_COLUMN, UPDATE_COLUMN, "reason"]


def _clean(v):
    """Stripped text, or None for an empty cell (None / NaN / blank)."""
    if not isinstance(v, str):
        return None if v is None or pd.isna(v) else str(v)
    return v.strip() or None


def _object_column(values, index):
    """Object column, so empty cells stay None (pandas 3 string columns would turn them into NaN)."""
    return pd.Series(list(values), index=index, dtype=object)


def _date_text(v):
    """'YYYY-MM-DD' (normalised) or None for an empty cell; ValueError for anything else."""
    if v is None:
        return None
    return datetime.strptime(v, DATE_FORMAT).date().isoformat()


def read_updates(path):
    """Returns (valid, invalid).

    valid:   DataFrame[csv_row, id, scheduled_date] - one row per id, scheduled_date 'YYYY-MM-DD' or None
             (empty cell -> NULL)
    invalid: DataFrame[csv_row, id, scheduled_date, reason] - rows that are skipped
    csv_row is the line number in the file (header = line 1).
    """
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    missing = [c for c in (KEY_COLUMN, UPDATE_COLUMN) if c not in df.columns]
    if missing:
        raise SetupError(f"{path}: columns {missing} not found (columns: {list(df.columns)})")

    df = pd.DataFrame({"csv_row": df.index + 2,
                       **{c: _object_column(map(_clean, df[c]), df.index) for c in (KEY_COLUMN, UPDATE_COLUMN)}})
    invalid = []

    no_id = df[KEY_COLUMN].isna()
    invalid.append(df[no_id].assign(reason=f"empty {KEY_COLUMN}"))
    df = df[~no_id]

    parsed, bad_date = [], []
    for v in df[UPDATE_COLUMN]:
        try:
            parsed.append(_date_text(v))
            bad_date.append(False)
        except ValueError:
            parsed.append(v)
            bad_date.append(True)
    df = df.assign(**{UPDATE_COLUMN: _object_column(parsed, df.index)})
    bad_date = pd.Series(bad_date, index=df.index)
    invalid.append(df[bad_date].assign(reason=f"{UPDATE_COLUMN} is not a date in the format {DATE_FORMAT}"))
    df = df[~bad_date]

    # The same id more than once: fine when every copy has the same date (kept once), otherwise all copies skipped
    df = df.drop_duplicates(subset=[KEY_COLUMN, UPDATE_COLUMN])
    conflict = df[KEY_COLUMN].duplicated(keep=False)
    invalid.append(df[conflict].assign(reason=f"{KEY_COLUMN} appears more than once with different {UPDATE_COLUMN}"))
    df = df[~conflict]

    invalid = pd.concat(invalid, ignore_index=True)[INVALID_COLUMNS].sort_values("csv_row")
    return df[["csv_row", KEY_COLUMN, UPDATE_COLUMN]].reset_index(drop=True), invalid.reset_index(drop=True)
