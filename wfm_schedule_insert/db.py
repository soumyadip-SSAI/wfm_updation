"""Postgres access: column metadata, existing rows and the INSERT."""
import psycopg2
from psycopg2 import sql

from wfm_schedule_update.config import SetupError

from .source import MATCH_COLUMNS, match_key, number_text

INTEGER_TYPES = {"smallint", "integer", "bigint"}


def _target(settings):
    return sql.SQL("{}.{}").format(sql.Identifier(settings.schema), sql.Identifier(settings.table))


def column_info(cur, settings):
    """{column: {"type", "identity", "sequence"}} in table order. sequence: the DB numbers the column itself."""
    cur.execute("""
        SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attidentity::text,
               a.attidentity <> '' OR coalesce(pg_get_expr(d.adbin, d.adrelid), '') LIKE '%%nextval(%%'
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum""", (settings.schema, settings.table))
    info = {name: {"type": typ, "identity": identity, "sequence": sequence}
            for name, typ, identity, sequence in cur.fetchall()}
    missing = [c for c in ("id", *MATCH_COLUMNS) if c not in info]
    if missing:
        raise SetupError(f"{settings.schema}.{settings.table}: table or columns {missing} not found")
    return info


def count_rows(cur, settings):
    cur.execute(sql.SQL("SELECT count(*) FROM {}").format(_target(settings)))
    return cur.fetchone()[0]


def count_ids(cur, settings, ids):
    """How many of these ids the table has."""
    cur.execute(sql.SQL("SELECT count(*) FROM {} WHERE id::text = ANY(%s)").format(_target(settings)), (ids,))
    return cur.fetchone()[0]


def existing_keys(cur, settings, upcs):
    """{match key: id} of the rows the table already has for these upcs."""
    cur.execute(sql.SQL("SELECT id::text, upc::text, survey_cycle::text, survey_phase::text FROM {} "
                        "WHERE upper(trim(upc::text)) = ANY(%s)").format(_target(settings)),
                ([u.strip().upper() for u in upcs],))
    return {match_key(*key): row_id for row_id, *key in cur.fetchall()}


def _preview_numbers(cur, settings, info, rows):
    """{column: first preview number} for the sequence columns the CSV leaves empty.

    A sequence does not roll back, so a dry run that used it would leave a gap in survey_no. The dry run sends
    max + 1, max + 2, ... itself instead.
    """
    start = {}
    for column, meta in info.items():
        if meta["sequence"] and column != "id" and not any(r.get(column) for r in rows):
            cur.execute(sql.SQL("SELECT coalesce(max({}), 0) + 1 FROM {}").format(
                sql.Identifier(column), _target(settings)))
            start[column] = cur.fetchone()[0]
    return start


def insert(cur, settings, info, rows, dry_run):
    """INSERT each row. Filled CSV cells are sent, empty ones are left to the DB (column default, else NULL).

    Returns ([inserted row as {column: text}], [(csv_row, error)]). Every row runs in its own savepoint, so all the bad
    rows are reported at once. The caller commits or rolls back.
    """
    preview = _preview_numbers(cur, settings, info, rows) if dry_run else {}
    ids, errors = [], []
    for n, row in enumerate(rows):
        values = {c: number_text(v) if info[c]["type"] in INTEGER_TYPES else v
                  for c, v in row.items() if c in info and v}
        values.update({c: str(first + n) for c, first in preview.items()})
        overriding = any(info[c]["identity"] == "a" for c in preview)
        query = sql.SQL("INSERT INTO {} ({}) {} VALUES ({}) RETURNING id::text").format(
            _target(settings),
            sql.SQL(", ").join(map(sql.Identifier, values)),
            sql.SQL("OVERRIDING SYSTEM VALUE" if overriding else ""),
            sql.SQL(", ").join(sql.SQL("%s::" + info[c]["type"]) for c in values))
        cur.execute("SAVEPOINT one_row")
        try:
            cur.execute(query, list(values.values()))
            row_id = cur.fetchone()[0]
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE")    # deferred foreign keys fail here, not at COMMIT
            cur.execute("RELEASE SAVEPOINT one_row")
            ids.append(row_id)
        except psycopg2.Error as e:
            cur.execute("ROLLBACK TO SAVEPOINT one_row")
            errors.append((row["csv_row"], str(e).strip()))

    # Read back, so the result shows defaults and anything a trigger changed
    cur.execute(sql.SQL("SELECT {} FROM {} WHERE id::text = ANY(%s)").format(
        sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(c)) for c in info), _target(settings)), (ids,))
    stored = {r["id"]: r for r in (dict(zip(info, values)) for values in cur.fetchall())}
    return [stored[i] for i in ids if i in stored], errors
