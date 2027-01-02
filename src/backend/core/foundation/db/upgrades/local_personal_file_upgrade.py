"""Preserve historical personal files before local SQLite unique indexes are added."""

from pathlib import PurePosixPath

import sqlalchemy as sa
from core.foundation.db.constants import PERSONAL_FILE_INDEX_NAMES, PERSONAL_FILE_INDEXES
from core.foundation.db.upgrades._sqlite_ddl import column_names, ensure_columns, table_names

JOURNAL = "personal_filename_repairs"


def _create_indexes(connection, artifacts):
    existing = {row["name"] for row in sa.inspect(connection).get_indexes("artifacts")}
    scope = ""
    for name, columns, predicate in PERSONAL_FILE_INDEXES:
        if name not in existing:
            sa.Index(
                name,
                *(artifacts.c[key] for key in columns),
                unique=True,
                sqlite_where=sa.text(scope + predicate),
            ).create(connection)


def _replacement(filename, artifact_id, scope, occupied):
    suffix = PurePosixPath(filename).suffix
    stem = filename[: -len(suffix)] if suffix else filename
    attempt = 0
    while True:
        tag = "__" + artifact_id + (f"_{attempt}" if attempt else "") + suffix
        prefix = stem.encode("utf8")[: max(0, 255 - len(tag.encode("utf8")))]
        name = prefix.decode("utf8", errors="ignore") + tag
        if (*scope, name) not in occupied:
            return name
        attempt += 1


def _indexes_in_place(bind):
    """Once both unique indexes exist SQLite refuses every duplicate, whichever release writes."""
    with bind.connect() as connection:
        inspector = sa.inspect(connection)
        if not inspector.has_table("artifacts"):
            return False
        return set(PERSONAL_FILE_INDEX_NAMES) <= {
            row["name"] for row in inspector.get_indexes("artifacts")
        }


def _live_files(connection, artifacts):
    """The rows that share the names, oldest first."""
    wanted = ["artifact_id", "user_id", "user_folder_id", "filename", "title"]
    query = sa.select(*(artifacts.c[name] for name in wanted)).where(
        artifacts.c.deleted_at.is_(None),
        artifacts.c.user_id.is_not(None),
        artifacts.c.filename.is_not(None),
    )
    ordering = [artifacts.c.created_at] if "created_at" in artifacts.c else []
    return connection.execute(query.order_by(*ordering, artifacts.c.artifact_id)).mappings().all()


def _folder_names(connection, metadata):
    """``(user, parent folder, name)`` of the live folders, which files may not take either."""
    folders = sa.Table("user_folders", metadata, autoload_with=connection)
    query = sa.select(folders.c.user_id, folders.c.parent_folder_id, folders.c.name)
    if "deleted_at" in folders.c:
        query = query.where(folders.c.deleted_at.is_(None))
    return {
        (r["user_id"], r["parent_folder_id"], r["name"])
        for r in connection.execute(query).mappings()
    }


def _rename_duplicates(connection, metadata, artifacts, rows, occupied) -> int:
    """Rename all but the first row of each name, each change noted in the journal."""
    seen, journal, renamed = set(), None, 0
    for row in rows:
        scope = (row["user_id"], row["user_folder_id"])
        key = (*scope, row["filename"])
        if key not in seen:
            seen.add(key)
            continue
        if journal is None:
            journal = sa.Table(
                JOURNAL,
                metadata,
                sa.Column("artifact_id", sa.String(64), primary_key=True),
                sa.Column("old_filename", sa.String(500), nullable=False),
                sa.Column("old_title", sa.String(500)),
                sa.Column("new_filename", sa.String(500), nullable=False),
                sa.Column("new_title", sa.String(500)),
            )
            journal.create(connection, checkfirst=True)
        name = _replacement(row["filename"], row["artifact_id"], scope, occupied)
        title = name if row["title"] == row["filename"] else row["title"]
        connection.execute(
            journal.insert().values(
                artifact_id=row["artifact_id"],
                old_filename=row["filename"],
                old_title=row["title"],
                new_filename=name,
                new_title=title,
            )
        )
        connection.execute(
            artifacts.update()
            .where(artifacts.c.artifact_id == row["artifact_id"])
            .values(filename=name, title=title)
        )
        occupied.add((*scope, name))
        renamed += 1
    return renamed


def reconcile_local_personal_filenames(bind):
    """Rename duplicate metadata atomically; never move bytes or change artifact IDs.

    The oldest row keeps its name. A durable journal records every change; the desktop
    installer's pre-upgrade backup restores original names if startup rolls back. SQLite's
    write lock spans repairs and index creation; a database that already has both indexes
    cannot hold duplicates and is left alone without a scan or a write lock.
    """
    report = {"renamed": 0}
    if bind.dialect.name != "sqlite" or _indexes_in_place(bind):
        return report
    with bind.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        tables = table_names(connection)
        if "artifacts" not in tables:
            return report
        if not {"artifact_id", "user_id", "filename", "title"}.issubset(
            column_names(connection, "artifacts")
        ):
            raise RuntimeError("Legacy artifacts schema lacks file identity columns")
        ensure_columns(
            connection,
            [
                ("artifacts", "user_folder_id", "VARCHAR(64)"),
                ("artifacts", "deleted_at", "DATETIME"),
            ],
            tables=tables,
        )
        metadata = sa.MetaData()
        artifacts = sa.Table("artifacts", metadata, autoload_with=connection)
        rows = _live_files(connection, artifacts)
        occupied = {(r["user_id"], r["user_folder_id"], r["filename"]) for r in rows}
        if "user_folders" in tables:
            occupied |= _folder_names(connection, metadata)
        report["renamed"] = _rename_duplicates(connection, metadata, artifacts, rows, occupied)
        _create_indexes(connection, artifacts)
    return report
