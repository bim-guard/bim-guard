"""Project standards and client-document association mixin for ProjectsService."""

from pathlib import Path

from app.constants import (
    DOCUMENT_CATEGORIES,
    STANDARD_UPLOAD_EXTENSIONS,
    get_standard_reference,
)
from app.document_upload_validation import safe_upload_name
from app.logging_config import get_logger
from app.utils import cache_db_query, invalidate_cache, now_iso_utc

logger = get_logger(__name__)


class ProjectAssociationsMixin:
    """Mixin providing standards and client-document association methods for ProjectsService."""

    # ── standards ────────────────────────────────────────────────────────────

    @cache_db_query(key_prefix="bimguard:projects:standards")
    def get_standards_by_project(self, project_id: int) -> list[dict]:
        """Return the standards selected for a project.

        Each row is enriched with ``name``, ``domain`` and ``description`` for
        notebook standards; uploaded standards fall back to their filename, so
        callers can render both kinds from one list.
        """
        rows = list(self._standards.rows_where("project_id = ?", [project_id]))
        for row in rows:
            meta = get_standard_reference(row.get("standard_id") or "")
            if meta is not None:
                row["name"] = meta["name"]
                row["domain"] = meta["domain"]
                row["description"] = meta["description"]
            else:
                row.setdefault("name", Path(row.get("file_path") or "").name or row.get("standard_id", ""))
                row.setdefault("domain", "Custom")
                row.setdefault("description", "")
        logger.debug("Loaded standards project_id=%d count=%d", project_id, len(rows))
        return rows

    def add_standard_to_project(
        self,
        project_id: int,
        standard_id: str,
        source: str = "notebook",
        file_path: str = "",
    ) -> dict | None:
        """Link one standard to a project, ignoring an existing identical link.

        The ``(project_id, standard_id, source)`` unique index makes a repeated
        submit a no-op rather than a duplicate row.
        """
        if source not in {"notebook", "uploaded"}:
            raise ValueError(f"source must be 'notebook' or 'uploaded', got {source!r}")

        existing = [
            row
            for row in self._standards.rows_where("project_id = ?", [project_id])
            if row.get("standard_id") == standard_id and row.get("source") == source
        ]
        if existing:
            logger.debug(
                "Standard already linked project_id=%d standard_id=%s", project_id, standard_id
            )
            return existing[0]

        now = now_iso_utc()
        row = self._standards.insert(
            {
                "project_id": project_id,
                "standard_id": standard_id,
                "source": source,
                "file_path": file_path,
                "created_at": now,
                "updated_at": now,
            }
        )
        invalidate_cache(f"bimguard:projects:standards:project_id={project_id}")
        invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        logger.info(
            "Standard linked project_id=%d standard_id=%s source=%s", project_id, standard_id, source
        )
        return row

    def set_standards_for_project(self, project_id: int, standard_ids: list[str]) -> int:
        """Replace a project's notebook standards with ``standard_ids``.

        Uploaded standards are left untouched, since they own a stored file that
        this method has no mandate to delete.

        Returns:
            The number of notebook standards linked afterwards.
        """
        current = self._standards.rows_where("project_id = ?", [project_id])
        wanted = set(standard_ids)
        for row in list(current):
            if row.get("source") == "notebook" and row.get("standard_id") not in wanted:
                self._standards.delete(row["id"])

        for standard_id in standard_ids:
            self.add_standard_to_project(project_id, standard_id, source="notebook")

        invalidate_cache(f"bimguard:projects:standards:project_id={project_id}")
        invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        logger.info("Standards set project_id=%d count=%d", project_id, len(wanted))
        return len(wanted)

    async def upload_custom_standard(self, project_id: int, upload) -> dict | None:
        """Store an uploaded standard document and link it to the project.

        Accepts ``.pdf`` and ``.docx`` only; anything else is rejected and
        ``None`` returned, matching how ``prepare_ifc_upload`` handles a bad file.
        """
        if not upload or not getattr(upload, "filename", None):
            return None

        filename = safe_upload_name(upload.filename)
        if not filename.lower().endswith(STANDARD_UPLOAD_EXTENSIONS):
            logger.warning("Rejected custom standard with unsupported type filename=%s", filename)
            return None

        content = await upload.read()
        if not content:
            logger.warning("Rejected empty custom standard filename=%s", filename)
            return None

        storage_ref = self._storage.save_upload(filename, content, f"standards/project-{project_id}")
        row = self.add_standard_to_project(
            project_id, standard_id=filename, source="uploaded", file_path=storage_ref
        )
        invalidate_cache(f"bimguard:projects:standards:project_id={project_id}")
        invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        logger.info(
            "Custom standard uploaded project_id=%d filename=%s bytes=%d",
            project_id,
            filename,
            len(content),
        )
        return row

    def remove_standard_from_project(self, standard_row_id: int) -> None:
        """Unlink one standard, deleting its stored file when it was uploaded."""
        row = self._standards.get(standard_row_id)
        if row is None:
            return
        project_id = row.get("project_id")
        if row.get("source") == "uploaded" and row.get("file_path"):
            self._storage.delete(row["file_path"])
        self._standards.delete(standard_row_id)
        if project_id:
            invalidate_cache(f"bimguard:projects:standards:project_id={project_id}")
            invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        else:
            invalidate_cache("bimguard:projects:standards")
            invalidate_cache("bimguard:projects:inputs")
        logger.info("Standard unlinked id=%d project_id=%s", standard_row_id, project_id)

    # ── client documents ─────────────────────────────────────────────────────

    @cache_db_query(key_prefix="bimguard:projects:docs")
    def get_client_documents_by_project(self, project_id: int) -> list[dict]:
        """Return the client documents uploaded against a project."""
        rows = list(self._client_documents.rows_where("project_id = ?", [project_id]))
        logger.debug("Loaded client documents project_id=%d count=%d", project_id, len(rows))
        return rows

    def link_library_documents(self, project_id: int, document_ids: list[int]) -> int:
        """Attach documents from the library to a project.

        ``client_documents`` holds a row per document attached to a project
        rather than a foreign key into ``documents``: the library row can be
        edited or deleted later, and a project's evidence trail should not
        change underneath it. The filename and storage reference are therefore
        copied, and the originating library id is recorded in ``description``
        so the two can still be matched.

        Already-linked documents are skipped, so re-submitting the wizard for
        the same project does not duplicate rows.

        Args:
            project_id: Owning project.
            document_ids: ``documents.id`` values chosen in the wizard.

        Returns:
            The number of documents newly linked.
        """
        if not document_ids:
            return 0

        # Imported here rather than at module scope: DocumentService is only
        # needed on this path, and a top-level import would couple every
        # ProjectsService construction to the documents table.
        from app.services.documents_service import DocumentService

        documents = DocumentService()
        already_linked = {
            row.get("file_path")
            for row in self.get_client_documents_by_project(project_id)
        }
        now = now_iso_utc()
        linked = 0

        for document_id in document_ids:
            document = documents.get_document(document_id)
            if not document:
                logger.warning(
                    "Skipped unknown library document project_id=%d document_id=%s",
                    project_id,
                    document_id,
                )
                continue

            file_path = str(document.get("file_path") or "")
            if file_path and file_path in already_linked and file_path != "":
                continue

            filename = str(document.get("filename") or f"document-{document_id}")
            extension = Path(filename).suffix.lstrip(".").lower()
            doc_category = str(document.get("doc_type") or "Specification")
            if doc_category not in DOCUMENT_CATEGORIES:
                doc_category = "Specification"
            self._client_documents.insert(
                {
                    "project_id": project_id,
                    "filename": filename,
                    "file_path": file_path,
                    "file_type": extension,
                    "category": doc_category,
                    "description": f"Linked from document library (id {document_id})",
                    "tags": "",
                    "upload_date": now,
                    "updated_at": now,
                }
            )
            already_linked.add(file_path)
            linked += 1

        if linked > 0:
            invalidate_cache(f"bimguard:projects:docs:project_id={project_id}")
            invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")

        logger.info(
            "Library documents linked project_id=%d requested=%d linked=%d",
            project_id,
            len(document_ids),
            linked,
        )
        return linked

    async def add_client_document(
        self,
        project_id: int,
        upload,
        category: str = "Other",
        description: str = "",
        tags: str = "",
    ) -> dict | None:
        """Store one client document and record its metadata.

        Args:
            project_id: Owning project.
            upload: Starlette ``UploadFile``.
            category: One of :data:`app.constants.DOCUMENT_CATEGORIES`.
            description: Optional free text.
            tags: Optional comma-separated tags.

        Returns:
            The inserted row, or ``None`` if no usable file was supplied.

        Raises:
            ValueError: if ``category`` is not a recognised value. The column
                carries a check constraint, so catching it here gives a better
                message than a Postgres violation.
        """
        if category not in DOCUMENT_CATEGORIES:
            raise ValueError(
                f"category must be one of {DOCUMENT_CATEGORIES!r}, got {category!r}"
            )
        if not upload or not getattr(upload, "filename", None):
            return None

        filename = safe_upload_name(upload.filename)
        content = await upload.read()
        if not content:
            logger.warning("Rejected empty client document filename=%s", filename)
            return None

        storage_ref = self._storage.save_upload(
            filename, content, f"client-documents/project-{project_id}"
        )
        now = now_iso_utc()
        row = self._client_documents.insert(
            {
                "project_id": project_id,
                "filename": filename,
                "file_path": storage_ref,
                "file_type": getattr(upload, "content_type", "") or Path(filename).suffix.lstrip("."),
                "category": category,
                "description": description.strip(),
                "tags": tags.strip(),
                "upload_date": now,
                "updated_at": now,
            }
        )
        invalidate_cache(f"bimguard:projects:docs:project_id={project_id}")
        invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        logger.info(
            "Client document stored project_id=%d filename=%s category=%s bytes=%d",
            project_id,
            filename,
            category,
            len(content),
        )
        return row

    def delete_client_document(self, document_id: int) -> None:
        """Delete one client document row and its stored file."""
        row = self._client_documents.get(document_id)
        if row is None:
            return
        project_id = row.get("project_id")
        if row.get("file_path"):
            self._storage.delete(row["file_path"])
        self._client_documents.delete(document_id)
        if project_id:
            invalidate_cache(f"bimguard:projects:docs:project_id={project_id}")
            invalidate_cache(f"bimguard:projects:inputs:project_id={project_id}")
        else:
            invalidate_cache("bimguard:projects:docs")
            invalidate_cache("bimguard:projects:inputs")
        logger.info("Client document deleted id=%d project_id=%s", document_id, project_id)

    @cache_db_query(key_prefix="bimguard:projects:inputs")
    def get_analysis_inputs(self, project_id: int) -> list[dict]:
        """Return standards and client documents as one list for the analyze forms.

        Both analysis pages offer a single multi-select spanning the two sources,
        so merging them here keeps that shape in one place. Each entry carries
        ``kind`` (``standard`` or ``document``) so the caller can label it.
        """
        merged: list[dict] = []
        for row in self.get_standards_by_project(project_id):
            merged.append(
                {
                    "kind": "standard",
                    "id": f"standard-{row.get('id')}",
                    "label": row.get("name") or row.get("standard_id", ""),
                    "detail": row.get("domain") or "",
                    "file_path": row.get("file_path") or "",
                }
            )
        for row in self.get_client_documents_by_project(project_id):
            merged.append(
                {
                    "kind": "document",
                    "id": f"document-{row.get('id')}",
                    "label": row.get("filename", ""),
                    "detail": row.get("category") or "",
                    "file_path": row.get("file_path") or "",
                }
            )
        return merged
