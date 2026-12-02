"""Postgres access: connection, column metadata, read-only comparison and the UPDATE itself."""
import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values

from .config import KEY_COLUMN, PAGE_SIZE, TIMESTAMP_COLUMN, UPDATE_COLUMN, SetupError

COLUMNS = (KEY_COLUMN, UPDATE_COLUMN, TIMESTAMP_COLUMN)


def connect(settings):
    conn = psycopg2.connect(connect_timeout=15, application_name="wfm_schedule_update", **settings.connect_kwargs())
    conn.autocommit = False
    return conn


def column_info(cur, schema, table):
    """{column: {"type", "not_null"}} for id, scheduled_date, updated_at; SetupError when the table / a column is
    missing."""
    cur.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
          AND a.attname = ANY(%s)""", (schema, table, list(COLUMNS)))
    info = {name: {"type": typ, "not_null": not_null} for name, typ, not_null in cur.fetchall()}
    missing = [c for c in COLUMNS if c not in info]
    if missing:
        raise SetupError(f"{schema}.{table}: table or columns {missing} not found")
    return info


def _chunks(items, size=PAGE_SIZE):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _values_template(info):
    """(%s::<id type>, %s::<scheduled_date type>): the CSV text is cast to the DB types, so a bad value fails here."""
    return f"(%s::{info[KEY_COLUMN]['type']}, %s::{info[UPDATE_COLUMN]['type']})"


def _target(schema, table):
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))


def compare(cur, schema, table, info, rows):
    """Read only. rows = [(id, new scheduled_date)].

    Returns [(id, found_in_db, db_value, new_value, changed, db_updated_at)], one entry per DB row that matched
    (several when the id is not unique in the DB), plus one entry with found_in_db False for each id the DB does not
    have. The values are compared in the DB after the cast, so a DATE / TIMESTAMP column compares correctly.
    """
    k, c, u = sql.Identifier(KEY_COLUMN), sql.Identifier(UPDATE_COLUMN), sql.Identifier(TIMESTAMP_COLUMN)
    query = sql.SQL(
        "SELECT v.{k}::text, t.{k} IS NOT NULL, t.{c}::text, v.{c}::text, t.{c} IS DISTINCT FROM v.{c}, t.{u}::text "
        "FROM (VALUES %s) AS v({k}, {c}) LEFT JOIN {target} AS t ON t.{k} = v.{k}"
    ).format(k=k, c=c, u=u, target=_target(schema, table)).as_string(cur)
    out = []
    for part in _chunks(rows):
        out += execute_values(cur, query, part, template=_values_template(info), page_size=len(part), fetch=True)
    return out


def update(cur, schema, table, info, rows):
    """UPDATE scheduled_date by id, only where the value differs, and set updated_at = now() on those rows.
    rows = [(id, new value)]. Returns (rows updated, the updated_at value written).
    now() is the transaction start time, so every row of one push gets the same updated_at."""
    k, c, u = sql.Identifier(KEY_COLUMN), sql.Identifier(UPDATE_COLUMN), sql.Identifier(TIMESTAMP_COLUMN)
    query = sql.SQL(
        "UPDATE {target} AS t SET {c} = v.{c}, {u} = now() FROM (VALUES %s) AS v({k}, {c}) "
        "WHERE t.{k} = v.{k} AND t.{c} IS DISTINCT FROM v.{c}"
    ).format(k=k, c=c, u=u, target=_target(schema, table)).as_string(cur)
    updated = 0
    for part in _chunks(rows):
        execute_values(cur, query, part, template=_values_template(info), page_size=len(part))
        updated += cur.rowcount
    cur.execute(sql.SQL("SELECT now()::{}::text").format(sql.SQL(info[TIMESTAMP_COLUMN]["type"])))
    return updated, cur.fetchone()[0]
