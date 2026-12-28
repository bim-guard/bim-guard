"""Checks, stores and records uploaded files. See spec 10.

A file arrives in one of two ways: sent to the API (``upload``), or sent straight to
storage by the browser and then confirmed (``register_pre_uploaded_file``). Both go
through :func:`app.services.file_checks.check_file` and both end in ``_record``.
Either the file ends up stored and recorded, or nothing of it is left behind.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from app.errors import FileRejected, UploadFailed
from app.logging_config import get_logger
from app.modules.contracts import IFCValidationReport
from app.services.file_checks import check_file, check_name_and_size, max_upload_bytes, messages
from app.services.ifc_validation_service import IFCValidationService
from app.services.object_storage import ObjectStorage
from app.services.persistence import PersistenceService
from app.utils import now_iso_utc

logger = get_logger(__name__)

_COLUMNS = {
    "id": int,
    "project_id": int,
    "kind": str,
    "filename": str,
    "storage_ref": str,
    "file_hash_sha256": str,
    "size_bytes": int,
    "created_at": str,
}


@dataclass(frozen=True)
class StoredFile:
    """A file that passed the checks and is stored and recorded."""

    record_id: int
    filename: str
    storage_ref: str
    file_hash_sha256: str
    size_bytes: int
    #: None when the validation service failed, and for documents, which it does not cover.
    validation_report: IFCValidationReport | None = None

    @property
    def validation_status(self) -> str:
        """The value for ``project_ifc_files.validation_status``."""
        return "validated" if self.validation_report else "not_validated"

    @property
    def warning(self) -> str | None:
        """What the user should know about a model that was accepted all the same."""
        if self.validation_report is None:
            return f"{self.filename} was attached, but it could not be validated."
        errors = messages(self.validation_report, "error")
        return f"{self.filename} was attached, but it has errors. {' '.join(errors)}" if errors else None


class FileUploadService:
    """Checks, stores and records uploaded files."""

    def __init__(self, *, storage=None, files_repo=None, validator: IFCValidationService | None = None) -> None:
        self._storage = storage if storage is not None else ObjectStorage()
        self._files = (
            files_repo if files_repo is not None else PersistenceService.get_table("uploaded_files", _COLUMNS)
        )
        self._validator = validator

    @staticmethod
    def _folder(project_id: int, kind: str) -> str:
        return f"uploads/{kind}/{project_id}"

    def upload(self, filename: str | None, path: Path, *, project_id: int, kind: str = "ifc") -> StoredFile:
        """Store a file that was sent to the API and saved at ``path``."""
        name, report = check_file(path, filename, kind, self._validator)
        try:
            reference = self._storage.save_file(name, path, self._folder(project_id, kind))
        except Exception as error:
            raise UploadFailed(f"{name} could not be stored: {error}") from error
        return self._record(reference, name, path, report, project_id, kind)

    def create_upload_url(
        self, filename: str | None, size: int | None, *, project_id: int, kind: str = "ifc"
    ) -> dict[str, str]:
        """Let the browser send one file to storage. Its content is checked on confirmation."""
        name = check_name_and_size(filename, size, kind)
        try:
            return self._storage.create_presigned_upload_url(name, self._folder(project_id, kind))
        except OSError as error:
            raise UploadFailed(str(error)) from error

    def register_pre_uploaded_file(
        self, filename: str | None, reference: str, *, project_id: int, kind: str = "ifc"
    ) -> StoredFile:
        """Check and record a file the browser sent to storage, or delete it from there."""
        # Until these pass, the reference may name a file in use, so it must not be deleted.
        if not self._storage.issued(reference, self._folder(project_id, kind)):
            raise FileRejected("This upload does not belong to this project.")
        if self._files.rows_where("storage_ref = ?", [reference]):
            raise FileRejected("This upload was already confirmed.")
        try:
            name = check_name_and_size(filename, None, kind)
            if Path(name).suffix.lower() != Path(reference).suffix.lower():
                raise FileRejected(f"{name} is not the file that was uploaded.")
            path = self._storage.fetch(reference, max_upload_bytes())
            name, report = check_file(path, name, kind, self._validator)
        except Exception as error:
            self._delete_object(reference)
            if isinstance(error, OSError):
                raise UploadFailed(str(error)) from error
            raise
        return self._record(reference, name, path, report, project_id, kind)

    def _record(
        self,
        reference: str,
        name: str,
        path: Path,
        report: IFCValidationReport | None,
        project_id: int,
        kind: str,
    ) -> StoredFile:
        try:
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
            row = {
                "project_id": project_id,
                "kind": kind,
                "filename": name,
                "storage_ref": reference,
                "file_hash_sha256": digest,
                "size_bytes": path.stat().st_size,
                "created_at": now_iso_utc(),
            }
            record_id = self._files.insert(row)["id"]
        except Exception as error:
            logger.exception("Upload could not be recorded ref=%s", reference)
            self._delete_object(reference)
            raise UploadFailed(f"{name} could not be recorded, so it was not kept. Please try again.") from error
        logger.info("Upload recorded project_id=%d kind=%s ref=%s", project_id, kind, reference)
        return StoredFile(record_id, name, reference, digest, row["size_bytes"], report)

    def discard(self, stored: StoredFile) -> None:
        """Undo an upload that turned out to have no use."""
        self._files.delete(stored.record_id)
        self._delete_object(stored.storage_ref)

    def _delete_object(self, reference: str) -> None:
        try:
            self._storage.delete(reference)
        except Exception:  # The caller already has a more useful error to report.
            logger.exception("Unused upload could not be deleted ref=%s", reference)
