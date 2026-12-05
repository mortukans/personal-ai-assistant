"""Content-addressed blob store under var/blobs/.

The DB only ever keeps a ``storage_key`` reference; bytes live on disk. Keys are
``<kind>/<sha256>`` so identical content de-duplicates.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from ..config import get_settings


def _os_path(path: Path) -> str:
    r"""Return an OS-usable path string.

    On Windows, prefix absolute paths with the extended-length marker ``\\?\`` so
    operations work past the legacy 260-char MAX_PATH limit. Deeply nested roots
    (e.g. a per-session scratch workspace) plus a 64-char content hash easily
    exceed 260 chars; without this, writes fail with FileNotFoundError.
    """
    p = os.path.abspath(str(path))
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        p = "\\\\?\\" + p
    return p


class BlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        os.makedirs(_os_path(root), exist_ok=True)

    def put(self, data: bytes, kind: str = "blob") -> tuple[str, str]:
        """Store bytes, return (storage_key, content_hash)."""
        digest = hashlib.sha256(data).hexdigest()
        rel = f"{kind}/{digest}"
        full = _os_path(self.root / rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if not os.path.exists(full):
            with open(full, "wb") as fh:
                fh.write(data)
        return rel, digest

    def get(self, storage_key: str) -> bytes:
        with open(_os_path(self.root / storage_key), "rb") as fh:
            return fh.read()

    def exists(self, storage_key: str) -> bool:
        return os.path.exists(_os_path(self.root / storage_key))

    def delete(self, storage_key: str) -> bool:
        """Remove a blob; True if it existed. Missing blobs are not an error."""
        full = _os_path(self.root / storage_key)
        try:
            os.remove(full)
        except FileNotFoundError:
            return False
        return True


_store: BlobStore | None = None


def get_blob_store() -> BlobStore:
    global _store
    if _store is None:
        _store = BlobStore(get_settings().blob_path)
    return _store


def set_blob_store(store: BlobStore | None) -> None:
    global _store
    _store = store
