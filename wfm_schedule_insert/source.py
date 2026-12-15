"""Read the rows to insert (empty id) and the latest table export from S3."""
import io
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from wfm_schedule_update.config import ROOT, SetupError

DEFAULT_INSERT_CSV = "06_wfm_survey_schedule_final 1.csv"
DEFAULT_SNAPSHOT_CSV = "s3://dhms-new-stgae/DHMS/DIC/PROD/Latest/wfm_survey_schedule.csv"
MATCH_COLUMNS = ("upc", "survey_cycle", "survey_phase")   # one schedule = one upc + cycle + phase
DB_COLUMNS = ("id", "survey_no", "created_at", "updated_at")   # set by the DB: never pushed, even if the CSV has values


def _parse(data):
    df = pd.read_csv(data, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    return df.apply(lambda column: column.str.strip())


def _require(df, columns, name):
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise SetupError(f"{name}: columns {missing} not found")


def number_text(value):
    """'1.0' -> '1', '2.50' -> '2.5'; anything that is not a number is returned unchanged."""
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    return format(number.normalize(), "f") if number.is_finite() else value


def match_key(upc, cycle, phase):
    """Comparison key, the same for '1' and '1.0' and for any letter case of the upc."""
    return (upc or "").strip().upper(), number_text(cycle or ""), number_text(phase or "")


def keys_of(df):
    return [match_key(*values) for values in df[list(MATCH_COLUMNS)].itertuples(index=False, name=None)]


def read_insert_csv(path):
    """(rows without id, rows with id). csv_row is the line number in the file (header = line 1)."""
    df = _parse(path)
    _require(df, ("id", *MATCH_COLUMNS), path)
    df.insert(0, "csv_row", range(2, len(df) + 2))
    blank = df.drop(columns="csv_row").eq("").all(axis=1)
    no_id = df["id"].eq("")
    return df[no_id & ~blank].reset_index(drop=True), df[~no_id].reset_index(drop=True)


def read_snapshot(location=None):
    """Latest table export: (DataFrame, location, last modified). An s3:// URI or a local file."""
    location = str(location or os.environ.get("SNAPSHOT_CSV") or DEFAULT_SNAPSHOT_CSV)
    if location.startswith("s3://"):
        import boto3
        from botocore.exceptions import BotoCoreError, ClientError

        bucket, _, key = location[len("s3://"):].partition("/")
        try:
            obj = boto3.client("s3").get_object(Bucket=bucket, Key=key)
            df, modified = _parse(io.BytesIO(obj["Body"].read())), obj["LastModified"]
        except (BotoCoreError, ClientError) as e:
            raise SetupError(f"Cannot read {location}: {e}\n   Check the AWS credentials (aws configure / AWS_* "
                             f"variables / instance role), or download the file and pass --snapshot <file>")
    else:
        path = Path(location)
        if not path.is_absolute() and not path.exists():
            path = ROOT / path
        if not path.exists():
            raise SetupError(f"Snapshot not found: {path}")
        df, modified = _parse(path), pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC")
    _require(df, ("id", *MATCH_COLUMNS), location)
    return df, location, modified
