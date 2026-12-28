"""Project service for project CRUD and legacy IFC mirror handling.

IFC model attachment/lifecycle lives in :class:`app.services.models_service.ModelsService`
-- this service only keeps the legacy ``projects.ifc_file_path``/``ifc_md5_hash``
mirror columns and the project row itself.
"""

from pathlib import Path

from app.constants import (
    ANALYSIS_TYPES,
    normalize_analysis_type,
)
from app.document_upload_validation import md5_hex, safe_upload_name
from app.logging_config import get_logger
from app.services.object_storage import ObjectStorage
from app.services.persistence import PersistenceService
from app.utils import (
    cache_db_query,
    invalidate_cache,
    now_iso_utc,
    rows_desc_by_id,
)

logger = get_logger(__name__)


def is_enhancement_authorized(token: str = "") -> bool:
    """Authorize explicit model mutation. Token is no longer required."""
    return True


#: Text columns a caller may set, with the value a new project starts with.
_DETAIL_DEFAULTS = dict.fromkeys(
    (
        "short_name", "client_name", "description", "country", "ifc_file_path", "ifc_md5_hash",
        "project_code", "originator", "volume_system", "level", "type", "role", "number",
    ),
    "",
) | {"status": "Draft", "suitability_code": "S0", "revision_code": "P01.01", "cde_state": "WIP"}


def _tidy(details: dict[str, str | None]) -> dict[str, str]:
    """Trim the details that were given. A blank value falls back to its default."""
    if unknown := details.keys() - _DETAIL_DEFAULTS.keys():
        raise TypeError(f"Not a project detail: {', '.join(sorted(unknown))}")
    tidy = {key: value.strip() or _DETAIL_DEFAULTS[key] for key, value in details.items() if value is not None}
    if "project_code" in tidy:
        tidy["project_code"] = tidy["project_code"].upper()
    return tidy


def _domain(analysis_type: str) -> str:
    """The canonical analysis domain, or an error for one that does not exist."""
    domain = normalize_analysis_type(analysis_type.strip())
    if domain not in ANALYSIS_TYPES:
        raise ValueError(f"There is no analysis domain called {analysis_type!r}.")
    return domain


class ProjectsService:
    """Encapsulates projects persistence and IFC file operations."""

    def __init__(
        self,
        *,
        projects_repo=None,
        storage=None,
        models_service=None,
        report_artifacts=None,
    ):
        """Initialize project storage and repositories with explicit dependency injection."""
        self._storage = storage if storage is not None else ObjectStorage()
        # Constructed lazily / defaulted here (rather than imported at module
        # scope) only for standalone use (tests, scripts); the app wires the
        # shared instance in via app.bootstrap.
        if models_service is None:
            from app.services.models_service import ModelsService

            models_service = ModelsService(storage=self._storage, project_mirror=self)
        self._models = models_service
        if report_artifacts is None:
            from app.services.report_artifacts import ReportArtifactService

            report_artifacts = ReportArtifactService(storage=self._storage)
        self._report_artifacts = report_artifacts
        # Bound after construction via bind_graph_services: bootstrap builds
        # GraphService/GraphTriplestoreService well after ProjectsService, so
        # neither can be a constructor argument here.
        self._graph_service = None
        self._graph_triplestore_service = None
        self._projects = (
            projects_repo
            if projects_repo is not None
            else PersistenceService.get_table(
                "projects",
                {
                    "id": int,
                    "name": str,
                    "short_name": str,
                    "client_name": str,
                    "description": str,
                    "status": str,
                    "country": str,
                    "analysis_type": str,
                    "ifc_file_path": str,
                    "ifc_md5_hash": str,
                    "created_at": str,
                    "updated_at": str,
                    "project_code": str,
                    "originator": str,
                    "volume_system": str,
                    "level": str,
                    "type": str,
                    "role": str,
                    "number": str,
                    "suitability_code": str,
                    "revision_code": str,
                    "cde_state": str,
                    "cde_approved_by": str,
                    "cde_approved_at": str,
                    "classification_standard": str,
                },
                required_columns={"ifc_file_path": str, "ifc_md5_hash": str},
            )
        )

    def bind_graph_services(self, graph_service=None, graph_triplestore_service=None) -> None:
        """Attach the graph/triplestore services after construction, for project-scoped cleanup on delete."""
        self._graph_service = graph_service
        self._graph_triplestore_service = graph_triplestore_service

    @cache_db_query(key_prefix="bimguard:projects:list")
    def list_projects(self):
        """Return all projects ordered by newest first."""
        return rows_desc_by_id(self._projects)

    def total_projects(self) -> int:
        """Return the number of stored projects."""
        return len(self.list_projects())

    @cache_db_query(key_prefix="bimguard:projects:item")
    def get_project(self, project_id: int):
        """Return a single project by primary key."""
        return self._projects.get(project_id)

    async def prepare_ifc_upload(self, ifc_file) -> tuple[str, str]:
        """Validate and persist an uploaded IFC file, returning path and MD5 hash."""
        if not ifc_file or not getattr(ifc_file, "filename", None):
            logger.warning("Skipped IFC upload because no file was supplied")
            return "", ""

        filename = safe_upload_name(ifc_file.filename)
        lower_name = filename.lower()
        if not (lower_name.endswith(".ifc") or lower_name.endswith(".ifczip") or lower_name.endswith(".zip")):
            logger.warning("Rejected non-IFC project upload filename=%s", filename)
            return "", ""

        content = await ifc_file.read()
        if not content:
            logger.warning("Rejected empty IFC upload filename=%s", filename)
            return "", ""

        is_zip = content.startswith(b"PK\x03\x04") or lower_name.endswith((".ifczip", ".zip"))
        if is_zip:
            try:
                import io
                import zipfile

                with zipfile.ZipFile(io.BytesIO(content)) as zf:
                    ifc_names = [
                        n
                        for n in zf.namelist()
                        if n.lower().endswith(".ifc") and not n.startswith("__MACOSX/")
                    ]
                    if not ifc_names:
                        names = [
                            n
                            for n in zf.namelist()
                            if not n.startswith("__MACOSX/") and not n.endswith("/")
                        ]
                        if len(names) == 1:
                            ifc_names = names
                    if not ifc_names:
                        logger.warning("Rejected ZIP upload with no IFC model inside filename=%s", filename)
                        return "", ""
                    with zf.open(ifc_names[0]) as member:
                        header_probe = member.read(256).lstrip(b"\xef\xbb\xbf \t\n\r")
            except Exception as exc:
                logger.warning(
                    "Rejected corrupted compressed IFC upload filename=%s error=%s", filename, exc
                )
                return "", ""
        else:
            header_probe = content[:256].lstrip(b"\xef\xbb\xbf \t\n\r")

        if not header_probe.startswith(b"ISO-10303-21;"):
            logger.warning("Rejected IFC upload with invalid signature filename=%s", filename)
            return "", ""

        ifc_md5_hash = md5_hex(content)
        storage_ref = self._storage.save_upload(filename, content, "uploads/ifc")
        logger.info("IFC upload prepared filename=%s bytes=%d", filename, len(content))
        return storage_ref, ifc_md5_hash

    def create_project(
        self,
        name: str,
        *,
        analysis_type: str = "",
        organization_id: int | None = None,
        classification_standard: str | None = None,
        **details: str,
    ):
        """Store a new project and return its row.

        ``details`` are the text columns in ``_DETAIL_DEFAULTS``.
        """
        label = name.strip()
        if not label:
            raise ValueError("A project needs a name.")
        stamp = now_iso_utc()
        row = _DETAIL_DEFAULTS | _tidy(details)
        row |= {"name": label, "analysis_type": _domain(analysis_type), "created_at": stamp, "updated_at": stamp}
        extras = {
            "organization_id": organization_id,
            "classification_standard": classification_standard or None,
            "client_name": row.pop("client_name") or None,
        }
        row |= {column: value for column, value in extras.items() if value is not None}

        project = self._projects.insert(row)
        invalidate_cache("bimguard:projects:list")
        logger.info("Created project %s (%s)", project.get("id"), row["status"])
        return project

    def update_project(
        self,
        project_id: int,
        name: str,
        *,
        description: str = "",
        status: str = "Draft",
        country: str = "",
        analysis_type: str = "",
        classification_standard: str | None = None,
        **details: str | None,
    ):
        """Update an existing project. Details left out, or given as None, keep their value."""
        updates = _tidy(details) | {
            "name": name.strip(),
            "description": description.strip(),
            "status": status,
        }
        if country:
            updates["country"] = country.strip()
        if analysis_type:
            updates["analysis_type"] = _domain(analysis_type)
        if classification_standard is not None:
            updates["classification_standard"] = classification_standard.strip() or None
        self.save_fields(project_id, **updates)
        return self.get_project(project_id)

    def save_fields(self, project_id: int, **fields) -> None:
        """Write the given columns of one project and forget its cached copies."""
        self._projects.update(updates=fields | {"updated_at": now_iso_utc()}, pk_values=project_id)
        for stale in (f"item:project_id={project_id}", "list"):
            invalidate_cache(f"bimguard:projects:{stale}")

    def delete_project(self, project_id: int):
        """Delete a project row by primary key.

        Also cascades into the graph database (Neo4j) and RDF
        triplestore, if configured: IFC element nodes/triples are ingested
        with a project_id tag (see bimguard_core.ifc_reader.ifc_graph and
        app.services.graph_triplestore_service), and were previously left
        behind after the owning project row was gone -- a GDPR erasure gap.
        Best-effort: a graph/triplestore failure must not block deleting the
        project itself. Stored files go too -- every model, enhancement output
        and report export the project owns -- since their rows cascade away
        with the project but the objects in storage do not.
        """
        project = self.get_project(project_id)
        if project is not None:
            self._models.delete_all_for_project(project_id)
            self._report_artifacts.delete_all_for_project(project_id)
        if self._graph_service is not None:
            try:
                self._graph_service.delete_project_data(str(project_id))
            except Exception:
                logger.warning("Graph cleanup failed for project_id=%d", project_id, exc_info=True)
        if self._graph_triplestore_service is not None:
            try:
                self._graph_triplestore_service.delete_project_graph(project_id)
            except Exception:
                logger.warning("Triplestore cleanup failed for project_id=%d", project_id, exc_info=True)
        self._projects.delete(project_id)
        invalidate_cache(f"bimguard:projects:item:project_id={project_id}")
        invalidate_cache("bimguard:projects:list")
        logger.info("Project deleted project_id=%d existed=%s", project_id, project is not None)

    def bulk_update_projects(
        self,
        project_ids: list[int],
        *,
        status: str | None = None,
        country: str | None = None,
        analysis_type: str | None = None,
    ) -> list[int]:
        """Update specified fields for multiple existing projects in bulk."""
        if not project_ids:
            return []

        updates: dict[str, str] = {"updated_at": now_iso_utc()}
        if status is not None and status.strip():
            updates["status"] = status.strip()
        if country is not None and country.strip():
            updates["country"] = country.strip()
        if analysis_type is not None and analysis_type.strip():
            updates["analysis_type"] = _domain(analysis_type)

        if len(updates) <= 1:
            return []

        updated_ids: list[int] = []
        for pid in project_ids:
            existing = self.get_project(pid)
            if existing is not None:
                self._projects.update(updates=updates, pk_values=pid)
                invalidate_cache(f"bimguard:projects:item:project_id={pid}")
                updated_ids.append(pid)

        if updated_ids:
            invalidate_cache("bimguard:projects:list")
            logger.info("Bulk updated %d projects fields=%s", len(updated_ids), list(updates.keys()))

        return updated_ids

    def bulk_delete_projects(self, project_ids: list[int]) -> list[int]:
        """Delete multiple projects by primary keys."""
        deleted_ids: list[int] = []
        for pid in project_ids:
            project = self.get_project(pid)
            if project is not None:
                self._models.delete_all_for_project(pid)
                self._projects.delete(pid)
                invalidate_cache(f"bimguard:projects:item:project_id={pid}")
                invalidate_cache(f"bimguard:projects:standards:project_id={pid}")
                invalidate_cache(f"bimguard:projects:docs:project_id={pid}")
                invalidate_cache(f"bimguard:projects:inputs:project_id={pid}")
                deleted_ids.append(pid)

        if deleted_ids:
            invalidate_cache("bimguard:projects:list")
            logger.info("Bulk deleted %d projects", len(deleted_ids))

        return deleted_ids


    def resolve_ifc_file(self, project_id: int) -> Path | None:
        """Return an existing IFC file path for a project, if present."""
        project = self.get_project(project_id)
        if project is None:
            return None

        ifc_file_path = project.get("ifc_file_path") or ""
        if not ifc_file_path:
            logger.debug("Project has no IFC file project_id=%d", project_id)
            return None

        local_path = self._storage.materialize_local_path(ifc_file_path)
        logger.debug("Resolved project IFC project_id=%d available=%s", project_id, local_path is not None)
        return local_path
