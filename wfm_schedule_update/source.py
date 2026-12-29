"""Read the modified CSV: id + the columns to update, validated before anything touches the DB."""
from datetime import datetime

import pandas as pd

from .config import DATE_FORMAT, KEY_COLUMN, SetupError

INVALID_COLUMNS = ["csv_row", KEY_COLUMN, "reason"]


def clean(v):
    """Stripped text, or None for an empty cell (None / NaN / blank)."""
    if not isinstance(v, str):
        return None if v is None or pd.isna(v) else str(v)
    return v.strip() or None


def object_column(values, index):
    """Object column, so empty cells stay None (pandas 3 string columns would turn them into NaN)."""
    return pd.Series(list(values), index=index, dtype=object)


def date_text(v):
    """'YYYY-MM-DD' (normalised) or None for an empty cell; ValueError for anything else."""
    if v is None:
        return None
    return datetime.strptime(v, DATE_FORMAT).date().isoformat()


def read_csv(path):
    """The whole CSV as text, every cell cleaned (None for empty), plus csv_row (line number, header = line 1)."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    out = pd.DataFrame({c: object_column(map(clean, df[c]), df.index) for c in df.columns})
    out.insert(0, "csv_row", df.index + 2)
    return out


def read_updates(path, columns, date_columns=()):
    """Returns (valid, invalid, full csv).

    valid:   DataFrame[csv_row, id, *columns] - one row per id; an empty cell is None (-> NULL);
             date_columns normalised to 'YYYY-MM-DD'
    invalid: DataFrame[csv_row, id, reason] - rows that are skipped
    """
    full = read_csv(path)
    missing = [c for c in (KEY_COLUMN, *columns) if c not in full.columns]
    if missing:
        raise SetupError(f"{path}: columns {missing} not found (columns: {list(full.columns)[1:]})")

    df = full[["csv_row", KEY_COLUMN, *columns]].copy()
    invalid = []

    no_id = df[KEY_COLUMN].isna()
    invalid.append(df[no_id].assign(reason=f"empty {KEY_COLUMN}"))
    df = df[~no_id]

    for c in date_columns:
        parsed, bad = [], []
        for v in df[c]:
            try:
                parsed.append(date_text(v))
                bad.append(False)
            except ValueError:
                parsed.append(v)
                bad.append(True)
        df = df.assign(**{c: object_column(parsed, df.index)})
        bad = pd.Series(bad, index=df.index)
        invalid.append(df[bad].assign(reason=f"{c} is not a date in the format {DATE_FORMAT}"))
        df = df[~bad]

    # The same id more than once: fine when every copy has the same values (kept once), otherwise all copies skipped
    df = df.drop_duplicates(subset=[KEY_COLUMN, *columns])
    conflict = df[KEY_COLUMN].duplicated(keep=False)
    invalid.append(df[conflict].assign(reason=f"{KEY_COLUMN} appears more than once with different values"))
    df = df[~conflict]

    invalid = pd.concat(invalid, ignore_index=True)[INVALID_COLUMNS].sort_values("csv_row")
    return df.reset_index(drop=True), invalid.reset_index(drop=True), full
