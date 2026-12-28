"""File upload — take an uploaded file into storage and record where it went.

File upload owns writes; the parser (``ifc_bytes_parser``) is pure read. This
module is the boundary between them: it puts bytes into object storage and
hands back a :class:`StoredFileRef` carrying the storage reference and the
SHA-256 of exactly those bytes.

WHY SHA-256 AND NOT MD5

    ``ProjectsService.prepare_ifc_upload`` records an ``ifc_md5_hash``, but
    model lineage (``resolve_analysis_ifc``) and the IFC bytes parser both key on
    SHA-256. Introducing a third scheme would guarantee they never agree, so
    this service uses SHA-256 and nothing else. The digest here is byte-identical
    to ``ifc_bytes_parser.sha256_of`` over the same content — a test asserts it,
    because that equality is what makes the cache key work across the two
    sessions.

FAILURE IS A VALUE, NOT AN EXCEPTION

    ``ObjectStorage.save_upload`` raises when the bucket is unreachable. Routes
    calling this service render a message; they do not catch storage errors. So
    every entry point returns :class:`UploadResponse` with ``success`` set, and
    the reason in ``error``. This mirrors the same rule the parser follows for
    unreadable models.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.logging_config import get_logger

logger = get_logger(__name__)

#: Storage subdirectories per kind of upload, so objects stay sorted by purpose.
SUBDIR_BY_KIND: dict[str, str] = {
    "ifc": "uploads/ifc",
    "document": "uploads/documents",
    "standard": "uploads/standards",
}

#: Accepted extensions per kind. An empty tuple means "accept anything".
EXTENSIONS_BY_KIND: dict[str, tuple[str, ...]] = {
    "ifc": (".ifc", ".ifczip", ".zip"),
    "document": (".pdf", ".docx"),
    "standard": (".pdf", ".docx"),
}

#: Upload ceiling. Matches the Supabase Storage bucket's own file_size_limit
#: (see supabase/config.toml) — that backend, not this constant, is the real
#: enforcement point, so refusing early here gives a clean message instead of
#: letting a bigger file reach ``ObjectStorage.save_upload`` and fail there
#: with a raw connection-drop error.
MAX_UPLOAD_BYTES: int = 50 * 1024 * 1024


@dataclass(frozen=True)
class StoredFileRef:
    """Where an uploaded file went, and what it hashed to.

    Attributes:
        storage_ref: Reference returned by :meth:`ObjectStorage.save_upload`,
            e.g. ``sb://bucket/uploads/ifc/<uuid>_model.ifc``. This is what
            the parser is handed.
        file_hash_sha256: Hex SHA-256 over the stored bytes. The lineage and
            re-parse cache key.
        filename: Original filename, stripped of any directory component.
        size_bytes: Length of the stored content.
        kind: One of :data:`SUBDIR_BY_KIND`.
    """

    storage_ref: str
    file_hash_sha256: str
    filename: str
    size_bytes: int
    kind: str


@dataclass(frozen=True)
class UploadResponse:
    """Outcome of an upload attempt.

    Attributes:
        success: Whether the bytes reached storage.
        ref: The stored reference on success, ``None`` on failure.
        error: Human-readable reason on failure, ``None`` on success.
        recorded: Whether the metadata row was written. ``False`` with
            ``success`` ``True`` means the file is safely stored but its row is
            not — the upload is not rolled back for a bookkeeping failure.
        validation_report: Pre-flight validation diagnostics for IFC models.
    """

    success: bool
    ref: StoredFileRef | None = None
    error: str | None = None
    recorded: bool = False
    validation_report: Any = None


def sha256_of(content: bytes) -> str:
    """Return the hex SHA-256 digest of ``content``.

    Deliberately the same computation as ``ifc_bytes_parser.sha256_of`` so the
    upload-side and parse-side cache keys agree.
    """
    return hashlib.sha256(content).hexdigest()


def sha256_file(filepath: Path) -> str:
    """Return the hex SHA-256 digest of a file on disk."""
    hasher = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _now_iso() -> str:
    """UTC timestamp in ISO 8601, second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _validate(filename: str, content: bytes, kind: str) -> str | None:
    """Return a rejection reason, or ``None`` if the upload is acceptable."""
    if kind not in SUBDIR_BY_KIND:
        return f"Unknown upload kind {kind!r}."

    safe_name = Path(filename or "").name
    if not safe_name:
        return "The file has no name."

    if not content:
        return "The file is empty."

    if len(content) > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        return f"The file is larger than the {limit_mb} MB upload limit."

    allowed = EXTENSIONS_BY_KIND.get(kind, ())
    if allowed and not safe_name.lower().endswith(allowed):
        return f"{safe_name} is not one of the accepted types: {', '.join(allowed)}."

    return None


def _validate_file(filename: str, filepath: Path, kind: str) -> str | None:
    """Return a rejection reason, or ``None`` if the file on disk is acceptable."""
    if kind not in SUBDIR_BY_KIND:
        return f"Unknown upload kind {kind!r}."

    safe_name = Path(filename or "").name
    if not safe_name:
        return "The file has no name."

    if not filepath.exists() or filepath.stat().st_size == 0:
        return "The file is empty."

    size_bytes = filepath.stat().st_size
    if size_bytes > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        return f"The file is larger than the {limit_mb} MB upload limit."

    allowed = EXTENSIONS_BY_KIND.get(kind, ())
    if allowed and not safe_name.lower().endswith(allowed):
        return f"{safe_name} is not one of the accepted types: {', '.join(allowed)}."

    return None
