"""Seed the wiki: the fixed _schema.md and an empty _index.md, never any pages.

Called from persona.ensure_seeded for every workspace, new or old; it also runs the
one-off migration of the old daily-journal layout (migration.migrate is idempotent), and
rewrites an AGENTS.md that still names the old daily files (migration.refresh_agents).
"""
from pathlib import Path

from personal_agent.memory import store
from personal_agent.constants import MEMORY_INDEX_FILE, MEMORY_LAYOUT_MARK, MEMORY_LAYOUT_VERSION, MEMORY_SCHEMA_FILE

TEMPLATES = Path(__file__).resolve().parent / "templates"


def schema_text():
    return (TEMPLATES / "_schema.md").read_text(encoding="utf-8")


def _missing(ident):
    """[(rel, template)] that must be written: a missing file, or a _schema.md that differs."""
    out = []
    for rel, name in ((MEMORY_SCHEMA_FILE, "_schema.md"), (MEMORY_INDEX_FILE, "_index.md")):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        current = store.read(ident, rel)
        # _schema.md is put back whenever it differs: no one may change it.
        if current is None or (rel == MEMORY_SCHEMA_FILE and current != text): out.append((rel, text))
    return out


def seed(ident, config=None):
    """Cheap when nothing is due: it runs on every prompt build. With the agent's config, a
    finished migration is not even looked up."""
    from personal_agent.memory import migration
    from personal_agent.workspace import files
    if _missing(ident):
        with files.workspace_lock(ident):
            for rel, text in _missing(ident):
                files._write_file(ident, rel, text, None)
    if config is None or config.get(MEMORY_LAYOUT_MARK) != MEMORY_LAYOUT_VERSION:
        migration.migrate(ident)
    # Also for workspaces migrated before AGENTS.md was rewritten instead of annotated.
    migration.refresh_agents(ident)
