"""Postgres access: connection, column metadata, read-only comparison and the UPDATE itself."""
import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values

from .config import KEY_COLUMN, PAGE_SIZE, TIMESTAMP_COLUMN, SetupError


def connect(settings):
    conn = psycopg2.connect(connect_timeout=15, application_name="wfm_schedule_update", **settings.connect_kwargs())
    conn.autocommit = False
    return conn


def column_info(cur, schema, table, required):
    """{column: {"type", "not_null"}} for every column of the table; SetupError when the table or one of the
    required columns is missing."""
    cur.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum""", (schema, table))
    info = {name: {"type": typ, "not_null": not_null} for name, typ, not_null in cur.fetchall()}
    missing = [c for c in (KEY_COLUMN, TIMESTAMP_COLUMN, *required) if c not in info]
    if missing:
        raise SetupError(f"{schema}.{table}: table or columns {missing} not found")
    return info


def _chunks(items, size=PAGE_SIZE):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _values_template(info, columns):
    """(%s::<id type>, %s::<column type>, ...): the CSV text is cast to the DB types, so a bad value fails here."""
    return "(" + ", ".join(f"%s::{info[c]['type']}" for c in (KEY_COLUMN, *columns)) + ")"


def _target(schema, table):
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))


def _names(columns):
    return sql.SQL(", ").join(sql.Identifier(c) for c in (KEY_COLUMN, *columns))


def compare(cur, schema, table, info, columns, rows):
    """Read only. rows = [(id, new value of columns[0], new value of columns[1], ...)].

    Returns one tuple per DB row that matched (several when the id is not unique in the DB), plus one with
    found False for each id the DB does not have:
        (id, found, db_updated_at, then per column: db_value, new_value, changed)
    The values are compared in the DB after the cast, so DATE / TIMESTAMP / numeric columns compare correctly.
    """
    k, u = sql.Identifier(KEY_COLUMN), sql.Identifier(TIMESTAMP_COLUMN)
    per_column = sql.SQL(", ").join(
        sql.SQL("t.{c}::text, v.{c}::text, t.{c} IS DISTINCT FROM v.{c}").format(c=sql.Identifier(c))
        for c in columns)
    query = sql.SQL(
        "SELECT v.{k}::text, t.{k} IS NOT NULL, t.{u}::text, {per_column} "
        "FROM (VALUES %s) AS v({names}) LEFT JOIN {target} AS t ON t.{k} = v.{k}"
    ).format(k=k, u=u, per_column=per_column, names=_names(columns),
             target=_target(schema, table)).as_string(cur)
    out = []
    for part in _chunks(rows):
        out += execute_values(cur, query, part, template=_values_template(info, columns), page_size=len(part),
                              fetch=True)
    return out


def fetch_text(cur, schema, table, columns, ids):
    """Read only: [id, *columns] as text for the given ids (for the report of the columns not updated)."""
    query = sql.SQL("SELECT {} FROM {} WHERE {}::text = ANY(%s)").format(
        sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(c)) for c in (KEY_COLUMN, *columns)),
        _target(schema, table), sql.Identifier(KEY_COLUMN))
    out = []
    for part in _chunks(ids):
        cur.execute(query, (part,))
        out += cur.fetchall()
    return out


def update(cur, schema, table, info, column, rows):
    """UPDATE one column by id, only where the value differs, and set updated_at = now() on those rows.
    rows = [(id, new value)]. Returns the number of rows updated.
    now() is the transaction start time, so every row of one push gets the same updated_at."""
    k, c, u = sql.Identifier(KEY_COLUMN), sql.Identifier(column), sql.Identifier(TIMESTAMP_COLUMN)
    query = sql.SQL(
        "UPDATE {target} AS t SET {c} = v.{c}, {u} = now() FROM (VALUES %s) AS v({k}, {c}) "
        "WHERE t.{k} = v.{k} AND t.{c} IS DISTINCT FROM v.{c}"
    ).format(k=k, c=c, u=u, target=_target(schema, table)).as_string(cur)
    updated = 0
    for part in _chunks(rows):
        execute_values(cur, query, part, template=_values_template(info, [column]), page_size=len(part))
        updated += cur.rowcount
    return updated


def now_text(cur, info):
    cur.execute(sql.SQL("SELECT now()::{}::text").format(sql.SQL(info[TIMESTAMP_COLUMN]["type"])))
    return cur.fetchone()[0]
