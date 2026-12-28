"""Access point for the upload service used by the API routes."""

from app.services.file_upload_service import FileUploadService


class IFCPipelineService:
    """Holds the services that handle incoming IFC models."""

    def __init__(self) -> None:
        self.upload_service = FileUploadService()
