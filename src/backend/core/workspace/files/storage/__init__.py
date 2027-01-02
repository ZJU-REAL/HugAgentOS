"""Object storage: one backend per process, chosen by ``STORAGE_TYPE`` (``factory``).

``protocol`` is what every backend offers. ``local``, ``s3``, ``oss`` and ``obs`` implement it, each with
its directory operations beside it; import a cloud backend from its own module, because the
Community Edition ships only some of them. ``entries`` describes stored objects and valid keys,
``ranged`` answers downloads, ``parallel`` runs independent requests side by side.
"""

from core.workspace.files.storage.factory import (
    generate_storage_key,
    get_storage,
    get_storage_backend,
)
from core.workspace.files.storage.local import LocalStorageBackend
from core.workspace.files.storage.protocol import StorageBackend

__all__ = [
    "StorageBackend",
    "LocalStorageBackend",
    "get_storage_backend",
    "get_storage",
    "generate_storage_key",
]
