"""Compare a database the migrations built with one built from the models (PostgreSQL)."""

import os
import re
import subprocess
import sys
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]

_COLUMNS = """
SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
       CASE WHEN a.attgenerated <> '' THEN pg_get_expr(d.adbin, d.adrelid) END
FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE n.nspname = 'public' AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
"""
_INDEXES = """
SELECT t.relname, i.relname, pg_get_indexdef(i.oid)
FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class t ON t.oid = x.indrelid
JOIN pg_namespace n ON n.oid = t.relnamespace WHERE n.nspname = 'public'
"""
_CONSTRAINTS = """
SELECT t.relname, k.conname, pg_get_constraintdef(k.oid)
FROM pg_constraint k JOIN pg_class t ON t.oid = k.conrelid
JOIN pg_namespace n ON n.oid = t.relnamespace WHERE n.nspname = 'public'
"""


def alembic(url, *args, expect_success=True):
    """Run one alembic command on ``url`` in its own process; returns its output."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args], cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "DATABASE_URL": url}, check=False,
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is expect_success, output[-4000:]
    return output


def _normal(definition):
    """A definition without what may differ harmlessly: the name and the order of listed values."""
    definition = re.sub(r"^(CREATE (?:UNIQUE )?INDEX )\S+ ", r"\1", definition)
    return re.sub(
        r"ARRAY\[([^\]]*)\]", lambda m: "ARRAY[" + ", ".join(sorted(m[1].split(", "))) + "]", definition
    )


def _snapshot(engine):
    with engine.connect() as connection:
        columns = {f"{r[0]}.{r[1]}": tuple(r[2:]) for r in connection.execute(text(_COLUMNS))}
        found = {}
        for kind, query in (("index", _INDEXES), ("constraint", _CONSTRAINTS)):
            for table, name, definition in connection.execute(text(query)):
                found[(table, kind, _normal(definition))] = f"{kind} {table}.{name}"
    return columns, found


def differences(migrated, modelled):
    """Every difference as one line, e.g. ``models only: index projects.ux_name``."""
    (columns, objects), (model_columns, model_objects) = _snapshot(migrated), _snapshot(modelled)
    tables = [{name.split(".")[0] for name in side} for side in (columns, model_columns)]
    lines = {f"migrations only: table {name}" for name in tables[0] - tables[1]}
    lines |= {f"models only: table {name}" for name in tables[1] - tables[0]}
    common = tables[0] & tables[1]
    for name in columns.keys() | model_columns.keys():
        if name.split(".")[0] not in common:
            continue
        ours, models = columns.get(name), model_columns.get(name)
        if ours is None or models is None:
            lines.add(f"{'models' if ours is None else 'migrations'} only: column {name}")
        elif (ours[0], ours[2]) != (models[0], models[2]):
            lines.add(f"type: {name} is {ours[0]} in migrations, {models[0]} in models")
        elif ours[1] != models[1]:
            lines.add(f"{'migrations' if ours[1] else 'models'} mandatory: {name} ({ours[0]})")
    for side, one, other in (("migrations", objects, model_objects), ("models", model_objects, objects)):
        lines |= {
            f"{side} only: {label}" for key, label in one.items() if key not in other and key[0] in common
        }
    return lines
