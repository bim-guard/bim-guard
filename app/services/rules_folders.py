"""Explicit folder synchronization and lifecycle collaborator for ``RuleService``."""

from __future__ import annotations

import threading
from typing import Any

from postgrest.exceptions import APIError

from app.services.db_adapters import SupabaseTableAdapter
from app.utils import invalidate_cache, now_iso_utc


class RuleFolderCollaborator:
    """Explicit collaborator for folder persistence, schema-fallback, and backfill."""

    _folders_synced_clients: set[int] = set()
    _folders_sync_lock = threading.Lock()

    def __init__(
        self,
        *,
        rules_repo,
        folders_repo,
        documents_service,
        list_by_ruleset,
        normalize_ruleset_id,
        normalize_category,
        normalize_mechanism_scope,
        infer_category,
    ) -> None:
        self._rules = rules_repo
        self._folders = folders_repo
        self._documents_service = documents_service
        self.list_by_ruleset = list_by_ruleset
        self.normalize_ruleset_id = normalize_ruleset_id
        self.normalize_category = normalize_category
        self._normalize_mechanism_scope = normalize_mechanism_scope
        self.infer_category = infer_category
        self._folders_enabled = True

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
        with RuleFolderCollaborator._folders_sync_lock:
            if key in RuleFolderCollaborator._folders_synced_clients:
                return
            self._sync_folders_from_rules()
            RuleFolderCollaborator._folders_synced_clients.add(key)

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

    def has_ruleset(self, ruleset_id: str) -> bool:
        """Return True if at least one rule with this ruleset_id exists."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized:
            return False
        return len(list(self._rules.rows_where("ruleset_id = ?", [normalized], limit=1))) > 0

    def folder_exists(self, ruleset_id: str) -> bool:
        """Return True if a folder row exists or any rule references the ruleset_id."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized:
            return False
        if self.has_ruleset(normalized):
            return True
        return any(
            self.normalize_ruleset_id(row.get("ruleset_id") or "") == normalized
            for row in self._folder_rows()
        )

    def create_folder(
        self,
        ruleset_id: str,
        display_name: str = "",
        description: str = "",
        mechanism_scope: str = "",
        category: str = "Arch",
    ) -> bool:
        """Create an empty folder row for later rule assignment."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized or self.folder_exists(normalized):
            return False

        self._ensure_folder(
            normalized,
            display_name=display_name,
            description=description,
            mechanism_scope=mechanism_scope,
            category=category,
        )
        return self.folder_exists(normalized)

    def update_folder_metadata(
        self,
        ruleset_id: str,
        display_name: str | None = None,
        description: str | None = None,
        mechanism_scope: str | None = None,
        category: str | None = None,
    ) -> bool:
        """Update metadata fields for an existing folder by ruleset_id."""
        normalized = self.normalize_ruleset_id(ruleset_id)
        if not normalized:
            return False

        now = now_iso_utc()
        for folder in self._folder_rows():
            if self.normalize_ruleset_id(folder.get("ruleset_id") or "") != normalized:
                continue
            updates: dict[str, Any] = {"updated_at": now}
            if display_name is not None:
                updates["display_name"] = display_name.strip()
            if description is not None:
                updates["description"] = description.strip()
            if mechanism_scope is not None:
                updates["mechanism_scope"] = self._normalize_mechanism_scope(mechanism_scope)
            if category is not None:
                cat_val = self.normalize_category(category)
                updates["category"] = cat_val
                for rule in self.list_by_ruleset(normalized):
                    self._rules.update(updates={"category": cat_val, "updated_at": now}, pk_values=rule["id"])

            self._folder_update(folder["id"], updates)
            return True

        if self.has_ruleset(normalized):
            self._ensure_folder(
                normalized,
                display_name=display_name or "",
                description=description or "",
                mechanism_scope=mechanism_scope or "",
                category=category or "",
            )
            return True

        return False

    def list_folders(self, category: str | None = None) -> list[dict]:
        """Return folder rows with current rule counts, ordered by ruleset_id."""
        rows = self.list_folders_with_rules(category=category)
        for row in rows:
            row.pop("rules", None)
        return rows

    def list_folders_with_rules(
        self, rules: list[dict] | None = None, category: str | None = None
    ) -> list[dict]:
        """Return folder rows with current rule counts and member rules attached."""
        all_rules = self._rules.rows if rules is None else rules

        by_ruleset: dict[str, list[dict]] = {}
        for r in all_rules:
            ruleset_id = self.normalize_ruleset_id(r.get("ruleset_id") or "")
            if not ruleset_id:
                continue
            by_ruleset.setdefault(ruleset_id, []).append(r)

        rows: list[dict] = []
        seen: set[str] = set()
        for folder in self._folder_rows():
            ruleset_id = self.normalize_ruleset_id(folder.get("ruleset_id") or "")
            if not ruleset_id or ruleset_id in seen:
                continue
            seen.add(ruleset_id)
            members = by_ruleset.get(ruleset_id, [])
            f_cat = folder.get("category") or self.infer_category(folder)
            rows.append(
                {
                    "id": folder.get("id"),
                    "ruleset_id": ruleset_id,
                    "display_name": (folder.get("display_name") or "").strip() or ruleset_id,
                    "description": (folder.get("description") or "").strip(),
                    "mechanism_scope": self._normalize_mechanism_scope(
                        folder.get("mechanism_scope")
                    ),
                    "category": self.normalize_category(f_cat),
                    "count": len(members),
                    "rules": members,
                }
            )

        for ruleset_id, members in by_ruleset.items():
            if ruleset_id in seen:
                continue
            inferred_cat = self.infer_category({"ruleset_id": ruleset_id, "rules": members})
            rows.append(
                {
                    "id": None,
                    "ruleset_id": ruleset_id,
                    "display_name": ruleset_id,
                    "description": "",
                    "mechanism_scope": "",
                    "category": inferred_cat,
                    "count": len(members),
                    "rules": members,
                }
            )

        if category:
            filter_cat = self.normalize_category(category)
            rows = [r for r in rows if r.get("category") == filter_cat]

        rows.sort(key=lambda row: ((row.get("display_name") or "").lower(), row["ruleset_id"]))
        return rows

    def rename_folder(self, old_id: str, new_id: str) -> int:
        """Bulk-rename a ruleset_id across every rule that has it. Returns rows updated."""
        old_id = self.normalize_ruleset_id(old_id)
        new_id = self.normalize_ruleset_id(new_id)
        if not old_id or not new_id or old_id == new_id:
            return 0

        now = now_iso_utc()
        updated = 0
        for rule in self.list_by_ruleset(old_id):
            self._rules.update(
                updates={"ruleset_id": new_id, "updated_at": now},
                pk_values=rule["id"],
            )
            updated += 1

        for folder in self._folder_rows():
            if self.normalize_ruleset_id(folder.get("ruleset_id") or "") != old_id:
                continue
            display_name = (folder.get("display_name") or "").strip()
            updates = {"ruleset_id": new_id, "updated_at": now}
            if not display_name or display_name == old_id:
                updates["display_name"] = new_id
            self._folder_update(folder["id"], updates)
            break
        self._ensure_folder(new_id)
        self._drop_folder_if_orphan(old_id)
        return updated

    def delete_folder(self, ruleset_id: str) -> int:
        """Delete every rule that belongs to a ruleset_id and remove the folder row."""
        ruleset_id = self.normalize_ruleset_id(ruleset_id)
        if not ruleset_id:
            return 0

        deleted = 0
        for rule in self.list_by_ruleset(ruleset_id):
            self._rules.delete(rule["id"])
            deleted += 1

        for folder in self._folder_rows():
            if self.normalize_ruleset_id(folder.get("ruleset_id") or "") == ruleset_id:
                self._folder_delete(folder["id"])
                break

        if deleted:
            invalidate_cache("bimguard:rules")
        invalidate_cache("bimguard:rules:folders")
        return deleted

    def get_folder_meta(self, ruleset_id: str) -> dict | None:
        """Return the ``rule_folders`` row for ``ruleset_id`` without its rules."""
        norm_id = self.normalize_ruleset_id(ruleset_id)
        if not norm_id:
            return None
        for folder in self._folder_rows():
            if self.normalize_ruleset_id(folder.get("ruleset_id") or "") == norm_id:
                return folder
        return None

    def get_folder(self, ruleset_id: str) -> dict | None:
        """Return a single folder dictionary matching ruleset_id with its member rules."""
        norm_id = self.normalize_ruleset_id(ruleset_id)
        if not norm_id:
            return None
        members = self.list_by_ruleset(norm_id)
        for f in self.list_folders_with_rules(rules=members):
            if self.normalize_ruleset_id(f.get("ruleset_id") or "") == norm_id:
                return f
        return None

    def bulk_update_folders(self, ruleset_ids: list[str], updates: dict[str, Any]) -> list[str]:
        """Update metadata/category/scope for multiple ruleset folders in bulk."""
        if not ruleset_ids or not updates:
            return []

        updated_folders: list[str] = []
        for rid in ruleset_ids:
            norm_id = self.normalize_ruleset_id(rid)
            if not norm_id:
                continue
            success = self.update_folder_metadata(
                ruleset_id=norm_id,
                category=updates.get("category"),
                mechanism_scope=updates.get("mechanism_scope"),
            )
            if success:
                updated_folders.append(norm_id)

        if updated_folders:
            invalidate_cache("bimguard:rules")
            invalidate_cache("bimguard:rules:folders")
        return updated_folders

    def bulk_delete_folders(self, ruleset_ids: list[str]) -> tuple[list[str], int]:
        """Delete multiple ruleset folders and member rules."""
        if not ruleset_ids:
            return [], 0

        deleted_folders: list[str] = []
        total_rules_deleted = 0
        for rid in ruleset_ids:
            norm_id = self.normalize_ruleset_id(rid)
            if not norm_id:
                continue
            deleted_count = self.delete_folder(norm_id)
            deleted_folders.append(norm_id)
            total_rules_deleted += deleted_count

        if deleted_folders:
            invalidate_cache("bimguard:rules")
            invalidate_cache("bimguard:rules:folders")
        return deleted_folders, total_rules_deleted
