"""Resolve an artifact's download record by file id."""

from typing import Any, Optional

from core.files.artifacts.store import get_artifact
from core.files.edition import artifact_access_metadata


def find_artifact_item(file_id: str, db: Any) -> Optional[dict[str, Any]]:
    """Resolve an artifact from DB first, then local store; ``None`` when unknown.

    DB is authoritative because edition-specific moves can rewrite
    ``storage_key``. The local index is only used as a fallback for
    tool-generated artifacts that never hit the DB.
    """
    from core.db.models import Artifact as ArtifactModel
    from core.files.artifacts.space_files import is_space_key
    from core.files.storage import get_storage

    artifact_obj = db.query(ArtifactModel).filter(ArtifactModel.artifact_id == file_id).first()
    if artifact_obj is not None:
        name, size = artifact_obj.filename or file_id, artifact_obj.size_bytes or 0
        if is_space_key(artifact_obj.storage_key):
            # The row points at the user's own file: its name and size are whatever they are now.
            # Once that file is gone, another one may take its place; this row must not open it.
            info = None if artifact_obj.deleted_at else get_storage().stat_object(artifact_obj.storage_key)
            if info is None:
                return None
            name, size = artifact_obj.storage_key.rpartition("/")[2], info.size
        return {
            "path": None,
            "name": name,
            "mime_type": artifact_obj.mime_type or "application/octet-stream",
            "size": size,
            "storage_key": artifact_obj.storage_key,
            "metadata": {
                "from_database": True,
                "deleted": artifact_obj.deleted_at is not None,
                **artifact_access_metadata(artifact_obj),
            },
        }
    return get_artifact(file_id)
