"""Where the memory wiki lives and what may be written where.

The wiki is /workspace/memory/: a fixed _schema.md, an _index.md that the organizer
rebuilds, and flat topic pages named <type>-<name>.md. USER.md and the pinned section of
MEMORY.md stay outside it and are written only on the owner's explicit request.
"""
import re
from personal_agent.constants import (
    MEMORY_DIR, MEMORY_FILE, MEMORY_INDEX_FILE, MEMORY_SCHEMA_FILE, MEMORY_TYPES, USER_FILE,
)


# <type>-<name>.md: lowercase letters, digits and single hyphens; Chinese names use pinyin.
PAGE_NAME = re.compile(r"^(" + "|".join(MEMORY_TYPES) + r")-[a-z0-9]+(?:-[a-z0-9]+)*$")


def slug(rel):
    """The page slug of memory/<slug>.md, or None for any other path."""
    parts = rel.split("/")
    if len(parts) != 2 or parts[0] != MEMORY_DIR or not parts[1].endswith(".md"): return None
    name = parts[1][:-3]
    return name if PAGE_NAME.match(name) else None


def is_page(rel):
    return slug(rel) is not None


def is_wiki(rel):
    """A topic page or one of the wiki's own files."""
    return is_page(rel) or rel in (MEMORY_SCHEMA_FILE, MEMORY_INDEX_FILE)


def is_memory(rel):
    """A file the memory store owns: USER.md, MEMORY.md and everything under memory/."""
    return rel in (USER_FILE, MEMORY_FILE) or rel.split("/")[0] == MEMORY_DIR
