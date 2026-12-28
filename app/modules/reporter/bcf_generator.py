"""Placeholder for the BCF 2.1 file writer. See spec 09."""

from types import SimpleNamespace

from app.errors import FeatureNotAvailable


class BCFIssue(SimpleNamespace):
    """The content of one BCF topic."""


def generate_bcf(issues: list[BCFIssue], filename: str = "issues.bcf") -> bytes:
    """Return a BCF archive holding one topic per issue."""
    raise FeatureNotAvailable("BCF export", spec="09")
