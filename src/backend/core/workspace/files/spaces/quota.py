"""Total-storage quota for the personal space (My Space)."""
from core.foundation.auth.capabilities import enforce_quota
from core.workspace.files.spaces.access import personal_grant
from core.workspace.files.spaces.tree import listing
from fastapi import HTTPException

# Usage is measured by walking the space; the bound only guards against runaway listings.
USAGE_SCAN_LIMIT = 200_000


def tree_bytes(storage, prefix: str) -> int:
    """Total size of the files stored under ``prefix``."""
    overflow = HTTPException(413, "Directory exceeds operation limit")
    total = seen = 0
    for items in listing(storage, prefix, limit=USAGE_SCAN_LIMIT, overflow=overflow):
        total += sum(item.size or 0 for item in items if not item.is_directory)
        seen += len(items)
        if seen > USAGE_SCAN_LIMIT:
            raise overflow
    return total


def personal_usage_bytes(storage, user_id: str) -> int:
    return tree_bytes(storage, personal_grant(user_id).prefix)


def ensure_space_quota(db, storage, grant, incoming: int, *, replacing: int = 0) -> None:
    """413 when writing ``incoming`` bytes into a personal space would exceed its owner's quota.

    ``replacing`` is the size of the file being overwritten, which stops counting once replaced.
    Team spaces are not limited here.
    """
    if grant.kind != "personal":
        return
    enforce_quota(
        db,
        grant.owner_id,
        "my_space_quota_mb",
        lambda: tree_bytes(storage, grant.prefix) - replacing,
        incoming,
        "我的空间",
    )
