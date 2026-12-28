"""File upload persistence service — stores validated uploads and records metadata."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from app.logging_config import get_logger
from app.modules.pipeline_io.file_upload import (
    SUBDIR_BY_KIND,
    StoredFileRef,
    UploadResponse,
    _now_iso,
    _validate,
    _validate_file,
    sha256_file,
    sha256_of,
)

if TYPE_CHECKING:
    from app.services.object_storage import ObjectStorage

logger = get_logger(__name__)


class FileUploadService:
    """Put uploaded bytes into object storage and record the result.

    Args:
        storage: Storage backend. Injected so tests can exercise the service
            without writing to a real bucket.
        table: Metadata table adapter. Injected for the same reason.
    """

    def __init__(self, storage: ObjectStorage | None = None, table=None) -> None:
        if storage is None:
            from app.services.object_storage import ObjectStorage as _ObjectStorage

            storage = _ObjectStorage()
        self._storage = storage
        self._table = table if table is not None else self._default_table()

    @staticmethod
    def _default_table():
        """Declare the ``uploaded_files`` table."""
        from app.services.persistence import PersistenceService

        return PersistenceService.get_table(
            "uploaded_files",
            {
                "id": int,
                "project_id": int,
                "kind": str,
                "filename": str,
                "storage_ref": str,
                "file_hash_sha256": str,
                "size_bytes": int,
                "created_at": str,
            },
            pk="id",
        )

    def upload(
        self,
        filename: str,
        content: bytes,
        *,
        project_id: int | None = None,
        kind: str = "ifc",
        run_preflight: bool = True,
    ) -> UploadResponse:
        """Validate ``content``, write it to object storage and record the ref."""
        rejection = _validate(filename, content, kind)
        if rejection:
            logger.warning(
                "Upload rejected filename=%s kind=%s reason=%s", filename, kind, rejection
            )
            return UploadResponse(success=False, error=rejection)

        safe_name = Path(filename.replace("\\", "/")).name
        validation_report = None

        if kind == "ifc" and run_preflight:
            try:
                from app.services.ifc_validation_service import DEFAULT_IFC_VALIDATION_SERVICE

                validation_report = DEFAULT_IFC_VALIDATION_SERVICE.validate_bytes(
                    content, filename=safe_name
                )
                if not validation_report.valid and validation_report.fatal_errors > 0:
                    logger.warning(
                        "Upload pre-flight validation failed filename=%s errors=%d",
                        safe_name,
                        validation_report.fatal_errors,
                    )
                    return UploadResponse(
                        success=False,
                        error=f"IFC Validation Failed: {validation_report.summary_message}",
                        validation_report=validation_report,
                    )
            except Exception as exc:
                logger.debug("IFC pre-flight check exception (non-fatal): %s", exc)

        file_hash = sha256_of(content)

        try:
            storage_ref = self._storage.save_upload(safe_name, content, SUBDIR_BY_KIND[kind])
        except Exception as exc:
            logger.exception("Upload failed filename=%s kind=%s", safe_name, kind)
            return UploadResponse(success=False, error=f"The file could not be stored: {exc}")

        ref = StoredFileRef(
            storage_ref=storage_ref,
            file_hash_sha256=file_hash,
            filename=safe_name,
            size_bytes=len(content),
            kind=kind,
        )
        recorded = self._record(ref, project_id)

        logger.info(
            "Upload succeeded filename=%s bytes=%d hash=%s",
            safe_name,
            len(content),
            file_hash,
        )

        return UploadResponse(
            success=True,
            ref=ref,
            recorded=recorded,
            validation_report=validation_report,
        )

    def register_pre_uploaded_file(
        self,
        filename: str,
        local_path: Path,
        storage_ref: str,
        *,
        project_id: int | None = None,
        kind: str = "ifc",
        run_preflight: bool = True,
    ) -> UploadResponse:
        """Register an already-uploaded file without copying it to a new storage key."""
        rejection = _validate_file(filename, local_path, kind)
        if rejection:
            logger.warning(
                "Upload rejected filename=%s kind=%s reason=%s", filename, kind, rejection
            )
            return UploadResponse(success=False, error=rejection)

        safe_name = Path(filename.replace("\\", "/")).name
        validation_report = None

        if kind == "ifc" and run_preflight:
            try:
                from app.services.ifc_validation_service import DEFAULT_IFC_VALIDATION_SERVICE

                validation_report = DEFAULT_IFC_VALIDATION_SERVICE.validate_file(
                    local_path, filename=safe_name
                )
                if not validation_report.valid and validation_report.fatal_errors > 0:
                    logger.warning(
                        "Upload pre-flight validation failed filename=%s errors=%d",
                        safe_name,
                        validation_report.fatal_errors,
                    )
                    return UploadResponse(
                        success=False,
                        error=f"IFC Validation Failed: {validation_report.summary_message}",
                        validation_report=validation_report,
                    )
            except Exception as exc:
                logger.debug("IFC pre-flight check exception (non-fatal): %s", exc)

        file_hash = sha256_file(local_path)
        size_bytes = local_path.stat().st_size

        ref = StoredFileRef(
            storage_ref=storage_ref,
            file_hash_sha256=file_hash,
            filename=safe_name,
            size_bytes=size_bytes,
            kind=kind,
        )
        recorded = self._record(ref, project_id)

        logger.info(
            "Registered pre-uploaded file filename=%s bytes=%d hash=%s",
            safe_name,
            size_bytes,
            file_hash,
        )

        return UploadResponse(
            success=True,
            ref=ref,
            recorded=recorded,
            validation_report=validation_report,
        )

    def _record(self, ref: StoredFileRef, project_id: int | None) -> bool:
        """Write the metadata row."""
        row = {
            "project_id": project_id,
            "kind": ref.kind,
            "filename": ref.filename,
            "storage_ref": ref.storage_ref,
            "file_hash_sha256": ref.file_hash_sha256,
            "size_bytes": ref.size_bytes,
            "created_at": _now_iso(),
        }
        try:
            self._table.insert(row)
            return True
        except Exception:
            logger.warning(
                "Upload stored but metadata row not written ref=%s", ref.storage_ref, exc_info=True
            )
            return False

    def find_by_hash(self, file_hash_sha256: str) -> list[dict]:
        """Return recorded uploads whose content hashed to ``file_hash_sha256``."""
        try:
            return list(
                self._table.rows_where("file_hash_sha256 = ?", [file_hash_sha256])
            )
        except Exception:
            logger.warning("Upload lookup by hash failed", exc_info=True)
            return []
