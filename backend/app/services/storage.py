from __future__ import annotations

import hashlib
import mimetypes
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core.config import get_settings

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]+")


@dataclass(frozen=True, slots=True)
class StoredFileInfo:
    storage_key: str
    size_bytes: int
    sha256: str
    mime_type: str


class StorageError(RuntimeError):
    """Raised when storage operations fail or violate path boundaries."""


class StorageBackend(ABC):
    @abstractmethod
    def save_bytes(
        self,
        *,
        user_id: str,
        category: str,
        filename: str,
        data: bytes,
        mime_type: str | None = None,
    ) -> StoredFileInfo:
        raise NotImplementedError

    @abstractmethod
    def resolve_local_path(self, storage_key: str) -> Path:
        raise NotImplementedError

    @abstractmethod
    def exists(self, storage_key: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def delete(self, storage_key: str) -> bool:
        raise NotImplementedError


class LocalDiskStorageBackend(StorageBackend):
    """Local filesystem storage with strict root-containment validation."""

    def __init__(self, root_dir: Path) -> None:
        self._root = root_dir.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def _safe_path(self, storage_key: str) -> Path:
        normalized = storage_key.replace("\\", "/").lstrip("/")
        if not normalized or ".." in Path(normalized).parts:
            raise StorageError("Invalid storage key.")
        target = (self._root / normalized).resolve()
        try:
            target.relative_to(self._root)
        except ValueError as exc:
            raise StorageError("Storage key escapes root boundary.") from exc
        return target

    def save_bytes(
        self,
        *,
        user_id: str,
        category: str,
        filename: str,
        data: bytes,
        mime_type: str | None = None,
    ) -> StoredFileInfo:
        safe_user = _SAFE_SEGMENT_RE.sub("_", str(user_id))
        safe_category = _SAFE_SEGMENT_RE.sub("_", category or "misc")
        ext = Path(filename or "file.bin").suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
            ext = ".bin"

        storage_key = f"users/{safe_user}/{safe_category}/{uuid.uuid4().hex}{ext}"
        target = self._safe_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

        detected_mime = (
            mime_type
            or mimetypes.guess_type(filename or "")[0]
            or "application/octet-stream"
        )
        digest = hashlib.sha256(data).hexdigest()
        return StoredFileInfo(
            storage_key=storage_key,
            size_bytes=len(data),
            sha256=digest,
            mime_type=detected_mime,
        )

    def resolve_local_path(self, storage_key: str) -> Path:
        target = self._safe_path(storage_key)
        if not target.is_file():
            raise FileNotFoundError(f"Stored file not found: {storage_key}")
        return target

    def exists(self, storage_key: str) -> bool:
        try:
            return self._safe_path(storage_key).is_file()
        except StorageError:
            return False

    def delete(self, storage_key: str) -> bool:
        target = self._safe_path(storage_key)
        if target.is_file():
            target.unlink()
            return True
        return False


@lru_cache(maxsize=1)
def get_storage_backend() -> StorageBackend:
    settings = get_settings()
    if settings.storage_backend != "local":
        raise StorageError(f"Unsupported storage backend for Phase 1: {settings.storage_backend}")
    return LocalDiskStorageBackend(settings.storage_root_path)
