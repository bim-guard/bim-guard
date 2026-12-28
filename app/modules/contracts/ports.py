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


@runtime_checkable
class ObjectStoragePort(Protocol):
    """Port for persisting uploaded binary assets to object storage."""

    def save_upload(self, filename: str, content: bytes, subdir: str) -> str:
        """Persist bytes and return a storage reference string."""
        ...


@runtime_checkable
class BSDDClientPort(Protocol):
    """Port for bSDD semantic verification clients."""

    def validate_element_semantics(
        self, element: Any, *, dictionary_uri: str = ...
    ) -> Any:
        """Validate one IFC element against bSDD constraints."""
        ...


@runtime_checkable
class RuleStorePort(Protocol):
    """Port for rule persistence stores consumed by RuleGenerator and seeders."""

    def count(self) -> int:
        """Return number of persisted rules."""
        ...

    def save_rule(self, rule: dict, source_doc: str = "") -> str:
        """Persist a single rule dict and return its rule ID."""
        ...


