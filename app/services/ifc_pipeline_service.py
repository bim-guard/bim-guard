"""Turns stored uploads into a project's models. Used by the API routes."""

from __future__ import annotations

from app.logging_config import get_logger
from app.services.file_upload_service import FileUploadService, StoredFile
from app.services.models_service import ModelsService

logger = get_logger(__name__)


class IFCPipelineService:
    """Attaches uploaded models, and cleans up after the ones that cannot be attached."""

    def __init__(self, *, models_service: ModelsService, upload_service: FileUploadService | None = None) -> None:
        self._models = models_service
        self.upload_service = upload_service if upload_service is not None else FileUploadService()

    def attach(self, project_id: int, stored: StoredFile, *, role: str = "context", is_primary: bool = False) -> dict:
        """Add a stored file to the project as a new model."""
        try:
            return self._models.attach_model(
                project_id,
                file_path=stored.storage_ref,
                file_name=stored.filename,
                role=role,
                is_primary=is_primary,
                validation_status=stored.validation_status,
            )
        except Exception:
            self._discard_if_unused(project_id, stored)
            raise

    def replace(self, project_id: int, model_id: int, stored: StoredFile) -> dict | None:
        """Swap a model's file for a stored one. Returns None if there is no such model."""
        row = None
        try:
            row = self._models.replace_model(
                project_id,
                model_id,
                storage_reference=stored.storage_ref,
                file_name=stored.filename,
                validation_status=stored.validation_status,
            )
        finally:
            if row is None:
                self._discard_if_unused(project_id, stored)
        return row

    def _discard_if_unused(self, project_id: int, stored: StoredFile) -> None:
        """Delete the file, unless the failure came after a model already pointed to it."""
        try:
            if not self._models.uses_file(project_id, stored.storage_ref):
                self.upload_service.discard(stored)
        except Exception:  # Its record remains, and the caller has a more useful error to report.
            logger.exception("Unused upload was kept ref=%s", stored.storage_ref)
