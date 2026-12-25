"""Bounded traversal and directory-safe storage writes."""
from typing import Iterator

from core.files.storage.parallel import each
from fastapi import HTTPException

_PAGE = 1000  # the most one listing request returns
_LISTINGS = 8  # directories listed side by side


def _parents(key):
    parts = key.rstrip("/").split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


def ensure_parents(storage, key, *, checked=None):
    """Refuse a path below a file. ``checked`` carries the parents one operation has
    already looked at, so writing many files checks each parent once."""
    checked = set() if checked is None else checked
    for parent in _parents(key):
        if parent in checked:
            continue
        entry = storage.stat_object(parent)
        if entry is not None and not entry.is_directory:
            raise HTTPException(409, "A parent path is a file")
        checked.add(parent)


def ensure_parents_of(storage, keys):
    """``ensure_parents`` for a batch of files."""
    parents = sorted({parent for key in keys for parent in _parents(key)})
    if any(entry is not None and not entry.is_directory for entry in each(storage.stat_object, parents)):
        raise HTTPException(409, "A parent path is a file")


def walk(storage, prefix, *, limit, overflow, invalid="Storage returned an invalid path") -> Iterator[list]:
    """Everything below ``prefix``, in batches, each directory before what it holds.

    ``overflow`` is raised for a single directory with more than ``limit`` entries; the
    caller bounds the total between batches.
    """
    def children(directory):
        found, cursor, cursors = [], None, set()
        while True:
            page = storage.list_directory(directory, cursor=cursor, limit=_PAGE)
            for item in page.entries:
                suffix = item.key[len(directory):].rstrip("/")
                if not item.key.startswith(directory) or not suffix or "/" in suffix:
                    raise HTTPException(502, invalid)
                found.append(item)
            if len(found) > limit:
                raise overflow
            cursor = page.next_cursor
            if not cursor:
                return found
            if cursor in cursors:
                raise HTTPException(502, "Storage returned a repeated cursor")
            cursors.add(cursor)

    pending, visited = [prefix], {prefix}
    while pending:
        batch, pending = pending[:_LISTINGS], pending[_LISTINGS:]
        items = [item for found in each(children, batch) for item in found]
        for item in items:
            if item.is_directory:
                if item.key in visited:
                    raise HTTPException(502, "Storage returned a repeated directory")
                visited.add(item.key)
                pending.append(item.key)
        yield items


def tree_entries(storage, prefix, *, limit=10000):
    overflow = HTTPException(413, "Directory exceeds operation limit")
    result = []
    for items in walk(storage, prefix, limit=limit, overflow=overflow):
        result.extend(items)
        if len(result) > limit:
            raise overflow
    return result


def copy_tree(storage, source, destination, entries):
    storage.make_directory(destination)
    for item in entries:
        if item.is_directory:
            storage.make_directory(destination + item.key[len(source):])
    each(
        lambda item: storage.copy_object(item.key, destination + item.key[len(source):]),
        (item for item in entries if not item.is_directory),
    )


def remove_tree(storage, prefix, entries):
    each(lambda item: storage.delete(item.key), (item for item in entries if not item.is_directory))
    for item in sorted(entries, key=lambda entry: len(entry.key), reverse=True):
        if item.is_directory:
            storage.remove_directory(item.key)
    storage.remove_directory(prefix)
