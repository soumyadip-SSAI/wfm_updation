"""Settings: constants + DB credentials / input file from .env (environment variables of the same name win)."""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # wfm_data_upload/
ENV_FILE = ROOT / ".env"
OUTPUT_DIR = ROOT / "output"                            # dry-run plans and live-run backups

KEY_COLUMN = "id"                  # rows are matched on this column
UPDATE_COLUMNS = ("scheduled_date",)  # default columns taken from the CSV (--columns to change)
TIMESTAMP_COLUMN = "updated_at"    # set to the time of the update (now()) on every row that changes
NEVER_UPDATED = (KEY_COLUMN, "created_at", TIMESTAMP_COLUMN, "survey_no")  # refused in --columns
DATE_FORMAT = "%Y-%m-%d"           # accepted format of DATE columns in the CSV
PAGE_SIZE = 1000                   # rows per SQL statement
SAMPLE_ROWS = 10                   # rows printed per section


class SetupError(Exception):
    """Missing settings / input file / table or column: nothing can be planned."""


def load_env(path=ENV_FILE):
    """KEY=VALUE lines of path into os.environ (variables already set win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    schema: str
    table: str
    input_csv: Path

    def connect_kwargs(self):
        return {"host": self.host, "port": self.port, "dbname": self.dbname,
                "user": self.user, "password": self.password}

    def describe(self):
        return f"{self.user}@{self.host}:{self.port}/{self.dbname}  table {self.schema}.{self.table}"


def get_settings(csv_override=None):
    load_env()
    missing = [k for k in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD") if not os.environ.get(k)]
    if missing:
        raise SetupError(f"Missing DB settings {missing}: set them in {ENV_FILE} or as environment variables")

    csv = Path(csv_override or os.environ.get("INPUT_CSV") or "wfm_survey_schedule.csv")
    if not csv.is_absolute():
        csv = csv if csv.exists() else ROOT / csv
    if not csv.exists():
        raise SetupError(f"Input CSV not found: {csv}")

    return Settings(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT") or "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        schema=os.environ.get("DB_SCHEMA") or "public",
        table=os.environ.get("DB_TABLE") or "wfm_survey_schedule",
        input_csv=csv.resolve(),
    )
