"""Placeholder for result exports (CSV, JSON, BCF and IDS). See spec 08."""

from app.errors import FeatureNotAvailable


def export(result: dict, fmt: str) -> tuple[bytes, str, str]:
    """Return an analysis result as ``(content, media type, file extension)``."""
    raise FeatureNotAvailable(f"{fmt.upper()} export", spec="08")
