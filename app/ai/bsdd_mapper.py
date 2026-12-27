"""Semantic bSDD property mapper for non-standard Revit/IFC property names."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from app.modules.contracts import BSDDPropertyItem
from app.services.bsdd_ontology_repository import (
    BSDDOntologyRepository,
    get_bsdd_ontology_repository,
)

_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _normalize_tokens(text: str) -> list[str]:
    """Split camelCase, snake_case, and punctuation into lowercase tokens."""
    expanded = _CAMEL_RE.sub(" ", text or "")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", expanded).strip().lower()
    return [tok for tok in cleaned.split() if tok]


@dataclass(slots=True)
class BSDDPropertyMatch:
    """Ranked bSDD property candidate for a raw IFC/Revit property name."""

    uri: str
    name: str
    code: str | None
    data_type: str | None
    units: str | None
    score: float
    match_method: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize match into a JSON-compatible dictionary."""
        return {
            "uri": self.uri,
            "name": self.name,
            "code": self.code,
            "data_type": self.data_type,
            "units": self.units,
            "score": self.score,
            "match_method": self.match_method,
        }


class SemanticBSDDMapper:
    """Map raw IFC/Revit property names to official bSDD property URIs.

    Uses the local DuckDB-backed ``BSDDOntologyRepository`` (16k+ classes,
    2.9k+ properties) with camelCase/snake_case normalization, token Jaccard
    overlap, and character similarity so mapping works deterministically
    offline without external network calls.
    """

    def __init__(self, repo: BSDDOntologyRepository | None = None) -> None:
        self._repo = repo if repo is not None else get_bsdd_ontology_repository()

    def map_property(
        self,
        raw_name: str,
        *,
        ifc_class: str | None = None,
        limit: int = 5,
    ) -> list[BSDDPropertyMatch]:
        """Return the top ranked bSDD property matches for *raw_name*."""
        query_tokens = _normalize_tokens(raw_name)
        if not query_tokens:
            return []

        self._repo._refresh_if_stale()
        canonical_query = " ".join(query_tokens)
        compact_query = "".join(query_tokens)

        class_boost_props: set[str] = set()
        if ifc_class:
            for cls_item in self._repo.search_classes(ifc_class, limit=3):
                for prop in cls_item.properties:
                    if prop.name:
                        class_boost_props.add(prop.name.lower())

        # Gather candidates from both normalized phrase and individual tokens.
        seen_uris: dict[str, BSDDPropertyItem] = {}
        for q in [raw_name, canonical_query, compact_query, *query_tokens]:
            if len(q.strip()) < 2:
                continue
            for item in self._repo.search_properties(q, limit=25):
                seen_uris.setdefault(item.uri, item)

        ranked: list[BSDDPropertyMatch] = []
        q_set = set(query_tokens)
        for item in seen_uris.values():
            cand_tokens = _normalize_tokens(item.name)
            if not cand_tokens:
                continue
            c_set = set(cand_tokens)
            canonical_cand = " ".join(cand_tokens)
            compact_cand = "".join(cand_tokens)

            if compact_cand == compact_query or item.name.lower() == raw_name.strip().lower():
                score = 1.0
                method = "exact"
            else:
                jaccard = len(q_set & c_set) / len(q_set | c_set)
                seq_sim = SequenceMatcher(None, canonical_query, canonical_cand).ratio()
                score = 0.55 * jaccard + 0.45 * seq_sim
                method = "lexical_semantic"

            if item.name.lower() in class_boost_props:
                score = min(1.0, score + 0.12)
                method = f"{method}+class_boost"

            ranked.append(
                BSDDPropertyMatch(
                    uri=item.uri,
                    name=item.name,
                    code=item.code,
                    data_type=item.data_type,
                    units=item.units,
                    score=round(score, 4),
                    match_method=method,
                )
            )

        ranked.sort(key=lambda m: (-m.score, m.name))
        return ranked[:limit]
