"""Stand-ins shared by tests that must not touch a database."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any


class MemoryTable:
    """A table adapter that keeps its rows in this process, keyed by ``id``."""

    def __init__(self, seed: Iterable[dict[str, Any]] = ()) -> None:
        self._by_id: dict[Any, dict[str, Any]] = {}
        for row in seed:
            self.insert(row)

    #: Services that inspect the known columns find none declared.
    columns_dict: dict[str, Any] = {}

    @property
    def rows(self) -> list[dict[str, Any]]:
        return [row.copy() for row in self._by_id.values()]

    def get(self, key: Any) -> dict[str, Any] | None:
        found = self._by_id.get(key)
        return found and found.copy()

    def insert(self, values: dict[str, Any]) -> dict[str, Any]:
        key = values.get("id") or max(self._by_id, default=0) + 1
        self._by_id[key] = {**values, "id": key}
        return self._by_id[key].copy()

    def insert_many(self, many: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.insert(values) for values in many]

    def update(self, *, updates: dict[str, Any], pk_values: Any) -> None:
        if pk_values in self._by_id:
            self._by_id[pk_values] |= updates

    def delete(self, key: Any) -> None:
        self._by_id.pop(key, None)

    def rows_where(self, where: str = "", values: Any = None, limit: int | None = None) -> list[dict[str, Any]]:
        """Rows matching ``column = ?`` conditions joined by AND."""
        wanted = dict(zip(re.findall(r"(\w+)\s*=\s*\?", where), values or ()))
        return [row for row in self.rows if wanted.items() <= row.items()][:limit]
