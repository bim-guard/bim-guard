"""Dependency-inversion Protocol ports for pure domain modules under ``app/modules/``."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ClauseGroundingPort(Protocol):
    """Port for clause-level knowledge-graph grounding lookups."""

    def class_candidates_for(self, clause_id: str | None) -> list[dict[str, Any]]:
        """Return candidate bSDD/IFC class metadata for a clause id."""
        ...

    def property_hints_for(self, clause_id: str | None) -> list[dict[str, Any]]:
        """Return property-hint dicts for a clause id."""
        ...

    def dependencies_for(self, clause_id: str | None) -> list[dict[str, Any]]:
        """Return clause dependency edges for a clause id."""
        ...

    def deontic_hint_for(self, clause_id: str | None) -> dict[str, Any] | None:
        """Return pre-verified deontic hint for a clause id, or None."""
        ...


@runtime_checkable
class StaticAssetReader(Protocol):
    """Port for reading static JSON reference payloads."""

    def get_asset_json(self, key: str) -> Any:
        """Return decoded JSON payload for ``key``, or None if absent."""
        ...
