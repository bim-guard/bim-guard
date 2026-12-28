"""Errors shared across the application."""


class FeatureNotAvailable(Exception):
    """A feature that was removed and has not been rebuilt yet."""

    def __init__(self, feature: str, spec: str) -> None:
        super().__init__(f"{feature} is being rebuilt and is not available yet.")
        self.spec = spec


class FileRejected(Exception):
    """An uploaded file broke a rule. The message tells the user which one."""


class UploadFailed(Exception):
    """A good file could not be stored or recorded, through no fault of the user."""
