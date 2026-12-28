"""Project, model, options, and project lifecycle contracts."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.contracts.base import (
    PROJECT_CODE_MAX_LENGTH,
    PROJECT_CODE_MIN_LENGTH,
    PROJECT_CODE_PATTERN,
    SHORT_NAME_MAX_LENGTH,
    SHORT_NAME_MIN_LENGTH,
    CDEState,
    IsoGovernanceFieldsOptional,
    IsoGovernanceFieldsRequired,
    TimestampFields,
)

__all__ = ['ProjectCreateRequest', 'ProjectUpdateRequest', 'ProjectBulkDeleteRequest', 'ProjectBulkUpdateRequest', 'ProjectBulkActionResponse', 'ProjectResponse', 'ModelResponse', 'ModelUpdateRequest', 'ModelUploadResponse', 'ModelAttachStatusResponse', 'ModelListResponse', 'ModelLineageResponse', 'ProjectListResponse', 'IfcUploadAttachResponse', 'ModelEnhancementResponse', 'IsoNamingValidationResponse', 'UploadLimitsResponse', 'UploadUrlRequest', 'UploadUrlResponse', 'ModelConfirmRequest']

ValidationStatus = Literal["unknown", "validated", "not_validated"]

# ---------------------------------------------------------------------------
# Project Contracts
# ---------------------------------------------------------------------------


class ProjectCreateRequest(BaseModel):

    client_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    name: str = Field(..., min_length=1, max_length=255, description="Project name")
    short_name: str = Field(
        ...,
        min_length=SHORT_NAME_MIN_LENGTH,
        max_length=SHORT_NAME_MAX_LENGTH,
        description="Short display nickname shown in the header and breadcrumbs",
    )
    description: Optional[str] = Field(default="", description="Optional description")
    country: str = Field(default="", description="Country label")
    analysis_type: str = Field(..., description="Analysis domain: Arch")
    organization_id: Optional[int] = Field(default=None, description="Owning organization ID")

    # ISO 19650 Container Naming & CDE Metadata
    project_code: str = Field(
        ...,
        min_length=PROJECT_CODE_MIN_LENGTH,
        max_length=PROJECT_CODE_MAX_LENGTH,
        pattern=PROJECT_CODE_PATTERN,
        description="ISO 19650 Project Code (2-6 alphanumeric characters)",
    )
    originator: Optional[str] = Field(default="", description="ISO 19650 Originator Code")
    volume_system: Optional[str] = Field(default="", description="ISO 19650 Volume/System Breakdown")
    level: Optional[str] = Field(default="", description="ISO 19650 Level/Location Breakdown")
    type: Optional[str] = Field(default="", description="ISO 19650 Type Code")
    role: Optional[str] = Field(default="", description="ISO 19650 Role/Discipline Code")
    number: Optional[str] = Field(default="", description="ISO 19650 Sequential Number")
    suitability_code: Optional[str] = Field(default="S0", description="ISO 19650 Suitability Code (S0-S4, A1-A4)")
    revision_code: Optional[str] = Field(default="P01.01", description="ISO 19650 Revision Code (P01.01, C01)")
    cde_state: CDEState = Field(default=CDEState.WIP, description="CDE State (WIP, SHARED, PUBLISHED, ARCHIVED)")

    # bSDD-backed project classification standard (e.g. uniclass_2015, omniclass_2020)
    classification_standard: Optional[str] = Field(
        default="", description="bSDD dictionary code used for this project's element/property classification"
    )

class ProjectUpdateRequest(IsoGovernanceFieldsOptional):
    """Payload for updating an existing project."""

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    short_name: Optional[str] = Field(
        None, min_length=SHORT_NAME_MIN_LENGTH, max_length=SHORT_NAME_MAX_LENGTH
    )
    description: Optional[str] = None
    status: Optional[str] = None
    country: Optional[str] = None
    analysis_type: Optional[str] = None

    # ISO 19650 Container Naming & CDE Metadata
    project_code: Optional[str] = Field(
        None,
        min_length=PROJECT_CODE_MIN_LENGTH,
        max_length=PROJECT_CODE_MAX_LENGTH,
        pattern=PROJECT_CODE_PATTERN,
    )
    classification_standard: Optional[str] = None

class ProjectBulkDeleteRequest(BaseModel):
    """Payload for deleting multiple projects in bulk."""

    project_ids: list[int] = Field(..., min_length=1, description="IDs of projects to delete")

class ProjectBulkUpdateRequest(BaseModel):
    """Payload for updating metadata on multiple projects in bulk."""

    project_ids: list[int] = Field(..., min_length=1, description="IDs of projects to update")
    status: Optional[str] = Field(None, description="Optional new status (Active, Draft, Archived)")
    country: Optional[str] = Field(None, description="Optional new country/jurisdiction")
    analysis_type: Optional[str] = Field(None, description="Optional new analysis domain")

class ProjectBulkActionResponse(BaseModel):
    """Response returned after executing a bulk project operation."""

    success_count: int = Field(..., description="Number of projects affected")
    affected_ids: list[int] = Field(default_factory=list, description="IDs of affected projects")

class ProjectResponse(IsoGovernanceFieldsRequired, TimestampFields):
    """Detailed response model for a project."""

    id: int
    name: str
    short_name: Optional[str] = ""
    client_name: str | None = None
    organization_id: Optional[int] = None
    description: Optional[str] = ""
    status: Optional[str] = "Draft"
    country: Optional[str] = ""
    analysis_type: Optional[str] = "Arch"
    ifc_file_path: Optional[str] = None
    ifc_md5_hash: Optional[str] = None

    # ISO 19650 & CDE fields
    project_code: Optional[str] = ""
    cde_approved_by: Optional[str] = ""
    cde_approved_at: Optional[str] = None
    classification_standard: Optional[str] = ""

class ModelResponse(IsoGovernanceFieldsRequired):
    """One IFC model attached to a project."""

    id: Optional[int] = Field(
        default=None,
        description=(
            "project_ifc_files.id; None for a model attached before that table "
            "existed, which is reported from projects.ifc_file_path"
        ),
    )
    project_id: int
    file_path: str = Field(..., description="ObjectStorage reference for the stored model")
    file_name: str = ""
    is_primary: bool = False
    role: str = Field(
        default="context",
        description="Discipline the model carries, e.g. structural; an open vocabulary",
    )
    uploaded_at: Optional[str] = None

    # IFC-derived summary metadata (cheap header/type-count reads taken at attach time)
    ifc_schema: Optional[str] = Field(
        default="", description="IFC schema version from the model header, e.g. IFC4, IFC2X3"
    )
    authoring_application: Optional[str] = Field(
        default="", description="Authoring application + version that produced this model"
    )
    storey_count: Optional[int] = Field(
        default=None, description="Count of IfcBuildingStorey entities"
    )
    element_count: Optional[int] = Field(
        default=None, description="Count of IfcElement occurrences"
    )
    discipline_summary: dict[str, int] = Field(
        default_factory=dict,
        description="Heuristic element-count breakdown by discipline (architectural/structural/mep/other)",
    )

    validation_status: ValidationStatus = Field(
        default="unknown",
        description=(
            "not_validated: the validation service failed on this file. unknown: the file was "
            "attached without being uploaded, or before this was recorded"
        ),
    )

    # ISO 19650 & CDE fields
    project_code: Optional[str] = ""
    cde_approved_by: Optional[str] = ""
    cde_approved_at: Optional[str] = None

class ModelUpdateRequest(BaseModel):
    """Payload for editing an attached model's naming/ISO 19650 fields.

    Every field is optional and independently applied: a caller sends only
    what the user actually changed. Does not touch the stored model bytes or
    the derived IFC summary columns.
    """

    file_name: Optional[str] = Field(default=None, description="Display name for the model")
    role: Optional[str] = Field(default=None, description="Discipline the model carries")
    project_code: Optional[str] = Field(default=None, description="ISO 19650 Project Code")
    originator: Optional[str] = Field(default=None, description="ISO 19650 Originator Code")
    volume_system: Optional[str] = Field(default=None, description="ISO 19650 Volume/System Breakdown")
    level: Optional[str] = Field(default=None, description="ISO 19650 Level/Location Breakdown")
    type: Optional[str] = Field(default=None, description="ISO 19650 Type Code")
    number: Optional[str] = Field(default=None, description="ISO 19650 Sequential Number")
    suitability_code: Optional[str] = Field(default=None, description="ISO 19650 Suitability Code (S0-S4, A1-A4)")
    revision_code: Optional[str] = Field(default=None, description="ISO 19650 Revision Code (P01.01, C01)")

class UploadLimitsResponse(BaseModel):
    """What the server accepts, for the interface to check before uploading."""

    max_upload_bytes: int

class UploadUrlRequest(BaseModel):
    """Payload to request a short-lived presigned URL for direct-to-storage uploads."""
    
    file_name: str = Field(..., min_length=1, description="Name of the file being uploaded")
    content_type: Optional[str] = Field(default=None, description="MIME type of the file")
    size_bytes: Optional[int] = Field(default=None, description="Size of the file in bytes")
    md5_hash: Optional[str] = Field(default=None, description="MD5 hash of the file for deduplication")

class UploadUrlResponse(BaseModel):
    """The presigned URL and storage reference for direct client upload."""
    
    signed_url: Optional[str] = Field(default=None, description="Short-lived HTTP PUT url for direct storage upload. Null if already exists.")
    storage_reference: str = Field(..., description="Persistent reference (sb://...) to supply in the confirm call")
    token: Optional[str] = Field(default="", description="Token if required for headers")
    already_exists: bool = Field(default=False, description="True if a file with the given hash already exists in storage")

class ModelConfirmRequest(BaseModel):
    """Payload to confirm a direct-to-cloud model upload and trigger background attachment."""

    storage_reference: str = Field(..., description="The reference generated by the upload-url endpoint")
    file_name: str = Field(..., description="Original filename")
    is_primary: bool = Field(default=False, description="Whether this is the primary model")
    role: str = Field(default="", description="Discipline the model carries")
    allow_project_code_mismatch: bool = Field(default=False, description="Attach even if ISO code differs")

class ModelReplaceConfirmRequest(BaseModel):
    """Payload to confirm a direct-to-cloud replacement of an existing model."""
    
    storage_reference: str = Field(..., description="The reference generated by the upload-url endpoint")
    file_name: str = Field(..., description="Original filename of the replacement file")

class ModelUploadResponse(BaseModel):
    """Outcome of attaching one or more IFC models to a project."""

    success: bool = True
    files: list[ModelResponse] = Field(default_factory=list)
    primary_id: Optional[int] = Field(
        default=None, description="id of the model the analysis runs start from"
    )
    processing: bool = Field(
        default=False,
        description=(
            "True when storing and attaching the models is still running in the "
            "background -- poll GET /projects/{id}/models/attach-status for "
            "completion instead of expecting `files`/`primary_id` here yet."
        ),
    )

class ModelAttachStatusResponse(BaseModel):
    """Progress of a background model-attach job started by a model upload."""

    processing: bool
    total: int
    attached: int
    error: Optional[str] = None
    warning: Optional[str] = Field(
        default=None, description="What the user should know about models that were attached: not validated, or with errors"
    )

class ModelListResponse(BaseModel):
    """A project's attached IFC models."""

    project_id: int
    models: list[ModelResponse] = Field(default_factory=list)

class ModelLineageResponse(BaseModel):
    """One immutable model-enhancement lineage record."""

    id: int
    project_id: int
    ifc_file_id: Optional[int] = Field(
        default=None, description="project_ifc_files.id this version was produced from, when known"
    )
    source_reference: str = ""
    output_reference: str = ""
    version: int
    source_version: Optional[int] = 0
    source_sha256: Optional[str] = ""
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None

class ProjectListResponse(BaseModel):
    """Paginated or listed collection of projects."""

    total: int = Field(..., description="Total number of projects")
    projects: list[ProjectResponse] = Field(default_factory=list)

# ---------------------------------------------------------------------------
# API Standards: Strict Contracts For Previously Untyped Endpoints
# ---------------------------------------------------------------------------


class IfcUploadAttachResponse(BaseModel):
    """Result of attaching one uploaded IFC model to a project."""

    success: bool
    filename: str
    size_bytes: int
    sha256: str
    validation_status: ValidationStatus = "unknown"

class ModelEnhancementResponse(BaseModel):
    """Outcome of running the IFC model-quality enhancement pipeline."""

    model_config = ConfigDict(extra="allow")

    success: bool = True
    ifc_file_id: Optional[int] = Field(
        default=None, description="project_ifc_files.id the enhancement was produced from, when known"
    )

class IsoNamingValidationResponse(BaseModel):
    """Result of validating a filename against the ISO 19650 National Annex format."""

    is_valid: bool
    fields: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
