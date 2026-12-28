"""Runtime settings kept in the database."""

from __future__ import annotations

from typing import Any

from app.services.persistence import PersistenceService
from app.utils import now_iso_utc

_SETTINGS_SCHEMA = {
    "key": str,
    "value": str,
    "value_type": str,
    "scope": str,
    "is_secret": int,
    "description": str,
    "updated_at": str,
}


class StaticDataService:
    """Reads and writes app settings."""

    def __init__(self, *, settings_repo=None) -> None:
        self._settings = (
            settings_repo
            if settings_repo is not None
            else PersistenceService.get_table("app_settings", _SETTINGS_SCHEMA, pk="key")
        )

    def upsert_setting(
        self,
        *,
        key: str,
        value: str,
        value_type: str = "string",
        scope: str = "runtime",
        is_secret: bool = False,
        description: str = "",
    ) -> dict:
        """Insert or update one application setting."""
        normalized_key = key.strip()
        if not normalized_key:
            raise ValueError("setting key is required")

        existing = self._settings.get(normalized_key)
        payload = {
            "value": value,
            "value_type": value_type,
            "scope": scope,
            "is_secret": int(bool(is_secret)),
            "description": description,
            "updated_at": now_iso_utc(),
        }

        if existing is None:
            return self._settings.insert({"key": normalized_key, **payload})

        self._settings.update(updates=payload, pk_values=normalized_key)
        return {"key": normalized_key, **payload}

    def get_setting(self, key: str, default: str = "") -> str:
        """Return a setting value by key or provided default."""
        row = self._settings.get(key.strip())
        if row is None:
            return default
        return str(row.get("value") or default)

    def list_settings(self) -> list[dict]:
        """Return all settings rows sorted by key."""
        rows = list(self._settings.rows)
        return sorted(rows, key=lambda row: str(row.get("key") or ""))

    def seed_default_settings_with_snapshot(self, defaults: list[dict[str, Any]]) -> dict[str, str]:
        """Ensure defaults exist and return a key/value snapshot with one initial read."""
        rows = self.list_settings()
        existing_values: dict[str, str] = {
            str(row.get("key") or "").strip(): str(row.get("value") or "")
            for row in rows
            if str(row.get("key") or "").strip()
        }

        for item in defaults:
            key = str(item.get("key") or "").strip()
            if not key or key in existing_values:
                continue
            value = str(item.get("value") or "")
            self._settings.insert(
                {
                    "key": key,
                    "value": value,
                    "value_type": str(item.get("value_type") or "string"),
                    "scope": str(item.get("scope") or "runtime"),
                    "is_secret": int(bool(item.get("is_secret") or False)),
                    "description": str(item.get("description") or ""),
                    "updated_at": now_iso_utc(),
                }
            )
            existing_values[key] = value

        return existing_values

    def seed_default_settings(self, defaults: list[dict[str, Any]]) -> int:
        """Insert missing settings from defaults without overwriting values."""
        existing_keys = {
            str(row.get("key") or "").strip()
            for row in self.list_settings()
            if str(row.get("key") or "").strip()
        }
        inserted = 0
        for item in defaults:
            key = str(item.get("key") or "").strip()
            if not key:
                continue
            if key in existing_keys:
                continue
            self._settings.insert(
                {
                    "key": key,
                    "value": str(item.get("value") or ""),
                    "value_type": str(item.get("value_type") or "string"),
                    "scope": str(item.get("scope") or "runtime"),
                    "is_secret": int(bool(item.get("is_secret") or False)),
                    "description": str(item.get("description") or ""),
                    "updated_at": now_iso_utc(),
                }
            )
            existing_keys.add(key)
            inserted += 1
        return inserted
