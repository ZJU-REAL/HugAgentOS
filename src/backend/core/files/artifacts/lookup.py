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

    artifact_obj = db.query(ArtifactModel).filter(ArtifactModel.artifact_id == file_id).first()
    if artifact_obj is not None:
        return {
            "path": None,
            "name": artifact_obj.filename or file_id,
            "mime_type": artifact_obj.mime_type or "application/octet-stream",
            "size": artifact_obj.size_bytes or 0,
            "storage_key": artifact_obj.storage_key,
            "metadata": {
                "from_database": True,
                "deleted": artifact_obj.deleted_at is not None,
                **artifact_access_metadata(artifact_obj),
            },
        }
    return get_artifact(file_id)
