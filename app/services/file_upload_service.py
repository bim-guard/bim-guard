"""Placeholder for storing uploaded files. See spec 10.

Every upload is refused, so nothing is stored without its safety checks.
"""

from dataclasses import dataclass
from typing import Any

from app.errors import FeatureNotAvailable


@dataclass
class UploadResponse:
    """The outcome of an upload."""

    success: bool
    ref: Any = None
    error: str | None = None
    recorded: bool = False
    validation_report: Any = None


class FileUploadService:
    """Checks, stores and records uploaded files."""

    def upload(self, *args: Any, **options: Any) -> UploadResponse:
        """Store a file sent through the API."""
        return self._refused()

    def register_pre_uploaded_file(self, *args: Any, **options: Any) -> UploadResponse:
        """Record a file the browser already sent to storage."""
        return self._refused()

    @staticmethod
    def _refused() -> UploadResponse:
        return UploadResponse(success=False, error=str(FeatureNotAvailable("File upload", spec="10")))
