"""Folder synchronization and lifecycle mixin for ``RuleService``."""

from __future__ import annotations

import threading
from typing import Any

from postgrest.exceptions import APIError

from app.services.db_adapters import SupabaseTableAdapter
from app.utils import invalidate_cache, now_iso_utc


class RuleFolderMixin:
    """Folder persistence, schema-fallback, and backfill helpers for ``RuleService``."""

    _folders_synced_clients: set[int] = set()
    _folders_sync_lock = threading.Lock()

    def _disable_folders_if_missing(self, exc: APIError) -> bool:
        """Disable folder-table operations when Supabase schema lacks rule_folders."""
        code = str(getattr(exc, "code", "") or "")
        message = str(getattr(exc, "message", "") or exc)
        if code == "PGRST205" or "rule_folders" in message:
            self._folders_enabled = False
            return True
        return False

    def _folder_rows(self) -> list[dict[str, Any]]:
        """Return folder rows, or an empty list when folder table is unavailable."""
        if not self._folders_enabled:
            return []
        try:
            return list(self._folders.rows)
        except APIError as exc:
            if self._disable_folders_if_missing(exc):
                return []
            raise

    def _folder_insert(self, payload: dict[str, Any]) -> None:
        """Insert into folder table when available."""
        if not self._folders_enabled:
            return
        try:
            self._folders.insert(payload)
            invalidate_cache("bimguard:rules")
        except APIError as exc:
            if not self._disable_folders_if_missing(exc):
                raise

    def _folder_update(self, folder_id: int, updates: dict[str, Any]) -> None:
        """Update a folder row when available."""
        if not self._folders_enabled:
            return
        try:
            self._folders.update(updates=updates, pk_values=folder_id)
            invalidate_cache("bimguard:rules")
        except APIError as exc:
            if not self._disable_folders_if_missing(exc):
                raise

    def _folder_delete(self, folder_id: int) -> None:
        """Delete a folder row when available."""
        if not self._folders_enabled:
            return
        try:
            self._folders.delete(folder_id)
            invalidate_cache("bimguard:rules")
        except APIError as exc:
            if not self._disable_folders_if_missing(exc):
                raise

    def _sync_folders_once(self) -> None:
        """Run :meth:`_sync_folders_from_rules` once per process for Supabase."""
        client = getattr(self._rules, "_client", None)
        if not isinstance(self._rules, SupabaseTableAdapter) or client is None:
            self._sync_folders_from_rules()
            return
        key = id(client)
        with RuleFolderMixin._folders_sync_lock:
            if key in RuleFolderMixin._folders_synced_clients:
                return
            self._sync_folders_from_rules()
            RuleFolderMixin._folders_synced_clients.add(key)

    def _sync_folders_from_rules(self) -> None:
        """Backfill folder rows from existing rule records during startup."""
        existing = {
            self.normalize_ruleset_id(row.get("ruleset_id") or "")
            for row in self._folder_rows()
            if self.normalize_ruleset_id(row.get("ruleset_id") or "")
        }
        now = now_iso_utc()
        for rule in self._rules.rows:
            ruleset_id = self.normalize_ruleset_id(rule.get("ruleset_id") or "")
            if not ruleset_id or ruleset_id in existing:
                continue
            cat = self.infer_category(rule)
            self._folder_insert(
                {
                    "ruleset_id": ruleset_id,
                    "display_name": ruleset_id,
                    "description": "",
                    "mechanism_scope": self._normalize_mechanism_scope(rule.get("mechanism")),
                    "category": cat,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            existing.add(ruleset_id)

    def _ensure_folder(
        self,
        ruleset_id: str,
        display_name: str = "",
        description: str = "",
        mechanism_scope: str = "",
        category: str = "",
    ) -> None:
        """Ensure a folder row exists for a non-empty ruleset_id."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized:
            return
        scope = self._normalize_mechanism_scope(mechanism_scope)
        cat = self.normalize_category(category, default="") or self.infer_category(
            {"ruleset_id": normalized, "mechanism": scope}
        )
        for row in self._folder_rows():
            row_id = self.normalize_ruleset_id(row.get("ruleset_id") or "")
            if row_id != normalized:
                continue

            updates: dict[str, Any] = {}
            incoming_name = (display_name or "").strip()
            incoming_desc = (description or "").strip()

            if incoming_name and not (row.get("display_name") or "").strip():
                updates["display_name"] = incoming_name
            if incoming_desc and not (row.get("description") or "").strip():
                updates["description"] = incoming_desc
            if scope and not (row.get("mechanism_scope") or "").strip():
                updates["mechanism_scope"] = scope
            if cat and not (row.get("category") or "").strip():
                updates["category"] = cat

            if updates:
                updates["updated_at"] = now_iso_utc()
                self._folder_update(row["id"], updates)
            return

        now = now_iso_utc()
        self._folder_insert(
            {
                "ruleset_id": normalized,
                "display_name": (display_name or normalized).strip() or normalized,
                "description": (description or "").strip(),
                "mechanism_scope": scope,
                "category": cat,
                "created_at": now,
                "updated_at": now,
            }
        )

    def _derive_folder_display_name(self, source_document_id: int | None) -> str:
        """Best-effort human-readable folder name from an uploaded source document's filename."""
        if not source_document_id:
            return ""
        try:
            doc = self._documents_service.get_document(source_document_id)
        except Exception:
            return ""
        filename = str((doc or {}).get("filename") or "").strip()
        if not filename:
            return ""
        stem = filename.rsplit(".", 1)[0] if "." in filename else filename
        return stem.strip()

    def _drop_folder_if_orphan(self, ruleset_id: str) -> None:
        """Delete a folder row when no rules reference its ruleset_id anymore."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized:
            return
        if self.has_ruleset(normalized):
            return

        for folder in self._folder_rows():
            if self.normalize_ruleset_id(folder.get("ruleset_id") or "") != normalized:
                continue
            self._folder_delete(folder["id"])
            break
