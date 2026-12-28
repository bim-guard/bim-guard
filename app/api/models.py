"""FastAPI router for IFC model attachment and lifecycle.

Split out of ``app.api.projects``: a project can hold many models, and each
one has a lifecycle of its own (attach, become primary, get replaced, get
deleted) independent of the project's. Mounted at ``/api`` (not
``/api/models``) so it can expose both the model-collection shape
(``/api/models``, ``/api/models/{model_id}``) and the project-scoped attach
routes (``/api/projects/{project_id}/models``) from one router.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from app.api.dependencies import (
    get_github_repo_service,
    get_ifc_pipeline_service,
    get_models_service,
)
from app.api.projects import get_authorized_project, get_authorized_project_flexible
from app.auth import CurrentUser, get_current_user
from app.errors import FileRejected, UploadFailed
from app.logging_config import get_logger
from app.modules.contracts import (
    AttachRepoModelsRequest,
    ModelAttachStatusResponse,
    ModelConfirmRequest,
    ModelListResponse,
    ModelReplaceConfirmRequest,
    ModelResponse,
    ModelUpdateRequest,
    ModelUploadResponse,
    UploadLimitsResponse,
    UploadUrlRequest,
    UploadUrlResponse,
)
from app.services import model_attach_tracker
from app.services.file_checks import (
    check_name_and_size,
    max_upload_bytes,
    read_chunks,
    write_within_limit,
)
from app.services.file_upload_service import StoredFile
from app.services.github_repo_service import GitHubRepoService
from app.services.ifc_pipeline_service import IFCPipelineService
from app.services.models_service import ModelsService

logger = get_logger(__name__)

router = APIRouter()


#: Role recorded for a model the caller gave no role for. Matches the column
#: default: a model whose discipline nobody stated is context for the ones that
#: have one, not a second primary.
DEFAULT_MODEL_ROLE = "context"


def _receive(files: list[UploadFile], folder: Path) -> list[tuple[str, Path]]:
    """Save every upload to disk, or reject them all.

    Checked as a set before anything is stored: a caller uploading the four
    discipline models of one building wants all four attached or none.
    """
    names = [check_name_and_size(upload.filename, upload.size) for upload in files]
    received = [(name, folder / str(index)) for index, name in enumerate(names)]
    for upload, (_, path) in zip(files, received):
        write_within_limit(read_chunks(upload.file), path)
    return received


def _roles_for(roles: list[str], count: int, primary_index: int) -> list[str]:
    """Align the roles list with the files list.

    ``roles`` is parallel to ``files`` when given. Omitting it entirely is the
    common case -- a caller who has not classified the models yet -- and is not
    an error; a partial list is, because there is no way to tell which files the
    roles it does hold were meant for.

    Raises:
        HTTPException: 400 if a non-empty ``roles`` does not match ``files``.
    """
    if roles and len(roles) != count:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"roles has {len(roles)} entries for {count} files; pass one role "
                "per file, or none at all."
            ),
        )
    if roles:
        return [(role or "").strip() or DEFAULT_MODEL_ROLE for role in roles]
    return [
        ModelsService.PRIMARY_ROLE if index == primary_index else DEFAULT_MODEL_ROLE
        for index in range(count)
    ]


def _not_found(project_id: int, model_id: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Project {project_id} has no attached model with ID {model_id}.",
    )


@router.get(
    "/models",
    response_model=ModelListResponse,
    summary="List the IFC models attached to a project",
)
def list_models(
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelListResponse:
    """Return a project's attached models, primary first.

    A project whose model predates ``project_ifc_files`` reports that model as a
    single primary entry with no ``id``, so a client renders one shape either
    side of the migration.

    Raises:
        HTTPException: 404 if the project does not exist. An existing project
            with no model is an empty list, not a 404 -- having no model yet is
            a state, not a missing resource.
    """
    models = [
        ModelResponse(**{"project_id": project_id, **row})
        for row in service.list_models(project_id)
    ]
    return ModelListResponse(project_id=project_id, models=models)


@router.get(  # Before /models/{model_id}, which would match it too.
    "/models/upload-limits",
    response_model=UploadLimitsResponse,
    summary="Get the largest model file the server accepts",
)
def get_upload_limits(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> UploadLimitsResponse:
    """Return the limit the server enforces, so the interface never keeps its own copy."""
    return UploadLimitsResponse(max_upload_bytes=max_upload_bytes())


@router.get(
    "/models/{model_id}",
    response_model=ModelResponse,
    summary="Get one of a project's attached IFC models",
)
def get_model(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelResponse:
    """Return one attached model, by ``project_ifc_files.id``.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
    """
    for row in service.list_models(project_id):
        if row.get("id") == model_id:
            return ModelResponse(**{"project_id": project_id, **row})
    raise _not_found(project_id, model_id)


@router.post(
    "/projects/{project_id}/models",
    response_model=ModelUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Attach one or more IFC models to a project (Multipart)",
)
def upload_models(
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    pipeline: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
    background_tasks: BackgroundTasks,
    files: Annotated[list[UploadFile], File(description="IFC models to attach")],
    primary_index: Annotated[int, Form()] = 0,
    roles: Annotated[list[str], Form()] = [],
) -> ModelUploadResponse:
    """Receive every model, then check, store and attach them in the background."""
    if not 0 <= primary_index < len(files):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"primary_index {primary_index} is outside the {len(files)} "
                "uploaded files; nothing was uploaded."
            ),
        )
    file_roles = _roles_for(roles, len(files), primary_index)

    # The request's own files are gone once the response is sent, so the job gets copies.
    folder = TemporaryDirectory(prefix="bim-guard-upload-")
    try:
        received = _receive(files, Path(folder.name))
        model_attach_tracker.start(project_id, total=len(received))
    except BaseException:
        folder.cleanup()
        raise

    def attach_all() -> None:
        with folder:
            uploads = [
                (name, partial(pipeline.upload_service.upload, name, path, project_id=project_id))
                for name, path in received
            ]
            _attach_in_background(project_id, uploads, file_roles, primary_index, pipeline)

    background_tasks.add_task(attach_all)
    return ModelUploadResponse(success=True, files=[], processing=True)


def _attach_in_background(
    project_id: int,
    uploads: list[tuple[str, Callable[[], StoredFile]]],
    roles: list[str],
    primary_index: int | None,
    pipeline: IFCPipelineService,
) -> None:
    """Store and attach every model, after the response was sent.

    ``uploads`` pairs each file's name with the call that checks and stores it.
    There is no request left to answer, so the outcome goes to
    :mod:`app.services.model_attach_tracker`, which the browser polls.
    """
    attached = 0
    warnings: list[str] = []
    try:
        for index, (_, store) in enumerate(uploads):
            stored = store()
            pipeline.attach(project_id, stored, role=roles[index], is_primary=index == primary_index)
            attached += 1
            if stored.warning:
                warnings.append(stored.warning)
            model_attach_tracker.update(project_id, attached=attached)
        error = None
    except (FileRejected, UploadFailed) as exc:
        error = str(exc)
    except Exception:
        logger.exception("Background model attach failed project_id=%d", project_id)
        error = f"{uploads[attached][0]} could not be attached."
    # Models attached before the failure stay: they are safely stored and recorded.
    if error and len(uploads) > 1:
        error = f"{error} {attached} of {len(uploads)} models were attached."
    model_attach_tracker.update(project_id, done=True, error=error, warning=" ".join(warnings) or None)


@router.post(
    "/projects/{project_id}/models/upload-url",
    response_model=UploadUrlResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Get a short-lived presigned URL to upload a model directly to storage",
)
def get_model_upload_url(
    project_id: int,
    payload: UploadUrlRequest,
    project: Annotated[dict, Depends(get_authorized_project)],
    pipeline: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
) -> UploadUrlResponse:
    """Let the browser send a model straight to storage, without passing through this server.

    The client uploads to this URL, then calls ``/confirm`` or ``/replace-confirm``.
    """
    target = pipeline.upload_service.create_upload_url(
        payload.file_name, payload.size_bytes, project_id=project_id
    )
    return UploadUrlResponse(**target)


@router.post(
    "/projects/{project_id}/models/confirm",
    response_model=ModelUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Confirm a direct-to-cloud model upload and attach it",
)
def confirm_model_upload(
    project_id: int,
    payload: ModelConfirmRequest,
    project: Annotated[dict, Depends(get_authorized_project)],
    pipeline: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
    background_tasks: BackgroundTasks,
) -> ModelUploadResponse:
    """Check and attach, in the background, a model the browser already sent to storage."""
    store = partial(
        pipeline.upload_service.register_pre_uploaded_file,
        payload.file_name,
        payload.storage_reference,
        project_id=project_id,
    )
    model_attach_tracker.start(project_id, total=1)
    background_tasks.add_task(
        _attach_in_background,
        project_id,
        [(payload.file_name, store)],
        [payload.role or DEFAULT_MODEL_ROLE],
        0 if payload.is_primary else None,
        pipeline,
    )
    return ModelUploadResponse(success=True, files=[], processing=True)


@router.get(
    "/projects/{project_id}/models/attach-status",
    response_model=ModelAttachStatusResponse,
    summary="Poll the status of a background model-attach job",
)
def get_attach_status(
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
) -> ModelAttachStatusResponse:
    """Report progress of the attach job started by the last model upload.

    ``processing`` is ``False`` both before any attach has run and once the
    last one has finished -- the caller distinguishes those by ``attached``
    and ``error``, or simply by having just received ``processing: True`` from
    the upload call that started this job.
    """
    job = model_attach_tracker.get(project_id)
    if job is None:
        return ModelAttachStatusResponse(processing=False, total=0, attached=0, error=None)
    return ModelAttachStatusResponse(
        processing=not job.done,
        total=job.total,
        attached=job.attached,
        error=job.error,
        warning=job.warning,
    )


@router.post(
    "/projects/{project_id}/models/from-repo",
    response_model=ModelUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Attach one or more IFC models from a GitHub repository to a project",
)
def attach_repo_models(
    project_id: int,
    payload: AttachRepoModelsRequest,
    project: Annotated[dict, Depends(get_authorized_project)],
    repo_service: Annotated[GitHubRepoService, Depends(get_github_repo_service)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelUploadResponse:
    """Attach model file(s) from a registered GitHub repository, by path.

    Unlike ``/models``, no bytes pass through this request: each model is
    recorded pointing at the repository's raw-content URL, which
    ``ObjectStorage`` already knows how to fetch and cache on demand.

    Raises:
        HTTPException: 404 if the project or repository does not exist; 400 if
            ``primary_index`` is out of range.
    """
    try:
        rows = repo_service.attach_models_to_project(
            project_id,
            repo_id=payload.repo_id,
            file_paths=payload.file_paths,
            primary_index=payload.primary_index,
        )
    except ValueError as exc:
        detail = str(exc)
        code = status.HTTP_404_NOT_FOUND if "Repository" in detail else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=detail)

    attached = [ModelResponse(**{"project_id": project_id, **row}) for row in rows]
    primary = service.get_primary(project_id)
    logger.info(
        "Project IFC models attached from repo project_id=%d repo_id=%d count=%d",
        project_id,
        payload.repo_id,
        len(attached),
    )
    return ModelUploadResponse(
        success=True,
        files=attached,
        primary_id=(primary or {}).get("id"),
    )


@router.post(
    "/models/{model_id}/primary",
    response_model=ModelResponse,
    summary="Set one of a project's attached IFC models as primary",
)
def set_primary_model(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelResponse:
    """Promote one of a project's models to primary, by ``project_ifc_files.id``.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
    """
    row = service.set_primary(project_id, model_id)
    if row is None:
        raise _not_found(project_id, model_id)
    return ModelResponse(**{"project_id": project_id, **row})


@router.post(
    "/models/{model_id}/refresh-metadata",
    response_model=ModelResponse,
    summary="Re-read schema/authoring-app/storey/element/discipline metadata for an attached model",
)
def refresh_model_metadata(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelResponse:
    """Re-extract a model's summary metadata without re-uploading it.

    For a row attached before this feature existed, or one whose extraction
    ran into a transient storage error the first time. Does not touch the
    stored model bytes.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
    """
    row = service.refresh_metadata(project_id, model_id)
    if row is None:
        raise _not_found(project_id, model_id)
    return ModelResponse(**{"project_id": project_id, **row})


@router.patch(
    "/models/{model_id}",
    response_model=ModelResponse,
    summary="Edit an attached model's display name, role, or ISO 19650 fields",
)
def update_model(
    model_id: int,
    project_id: int,
    payload: ModelUpdateRequest,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> ModelResponse:
    """Update naming/ISO 19650 fields on an attached model.

    Every field in the payload is optional; only the ones actually sent are
    changed. Does not touch the stored model bytes -- see the ``/replace``
    endpoint for swapping the IFC file itself.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
    """
    row = service.update_model(project_id, model_id, **payload.model_dump(exclude_unset=True))
    if row is None:
        raise _not_found(project_id, model_id)
    return ModelResponse(**{"project_id": project_id, **row})


@router.post(
    "/models/{model_id}/replace",
    response_model=ModelResponse,
    summary="Replace the stored IFC file of an attached model with a new upload",
)
def replace_model(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    pipeline: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
    file: Annotated[UploadFile, File(description="Replacement IFC model")],
) -> ModelResponse:
    """Swap an attached model's bytes for a new upload, in place.

    The row's ``id``, role, and ISO 19650 fields are kept; only the file
    itself and its derived summary metadata (schema, storey/element counts,
    discipline breakdown) change. If the replaced model was primary,
    ``projects.ifc_file_path`` is repointed at the new object.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
        FileRejected: answered as 400, if the upload fails a check.
    """
    with TemporaryDirectory(prefix="bim-guard-upload-") as folder:
        [(name, path)] = _receive([file], Path(folder))
        stored = pipeline.upload_service.upload(name, path, project_id=project_id)
    return _replaced(project_id, model_id, stored, pipeline)


def _replaced(
    project_id: int, model_id: int, stored: StoredFile, pipeline: IFCPipelineService
) -> ModelResponse:
    row = pipeline.replace(project_id, model_id, stored)
    if row is None:
        raise _not_found(project_id, model_id)
    return ModelResponse(**{"project_id": project_id, **row})


@router.post(
    "/models/{model_id}/replace-confirm",
    response_model=ModelResponse,
    summary="Confirm a direct-to-cloud replacement of an attached model",
)
def replace_model_confirm(
    model_id: int,
    project_id: int,
    payload: ModelReplaceConfirmRequest,
    project: Annotated[dict, Depends(get_authorized_project)],
    pipeline: Annotated[IFCPipelineService, Depends(get_ifc_pipeline_service)],
) -> ModelResponse:
    """Like ``/replace``, for a file the browser already sent to storage."""
    stored = pipeline.upload_service.register_pre_uploaded_file(
        payload.file_name, payload.storage_reference, project_id=project_id
    )
    return _replaced(project_id, model_id, stored, pipeline)


@router.delete(
    "/models/{model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Detach and delete one of a project's attached IFC models",
)
def delete_model(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project)],
    service: Annotated[ModelsService, Depends(get_models_service)],
) -> None:
    """Remove one of a project's models, by ``project_ifc_files.id``.

    Deleting the primary model promotes the next remaining one; deleting a
    project's last model leaves it with none, which is a valid state.

    Raises:
        HTTPException: 404 if the project does not exist or holds no such model.
    """
    deleted = service.delete_model(project_id, model_id)
    if deleted is None:
        raise _not_found(project_id, model_id)


@router.get(
    "/models/{model_id}/download",
    summary="Download one of a project's attached IFC models",
)
def download_model(
    model_id: int,
    project_id: int,
    project: Annotated[dict, Depends(get_authorized_project_flexible)],
    service: Annotated[ModelsService, Depends(get_models_service)],
):
    try:
        row, local_path = service.resolve_model_path(project_id, model_id)
    except Exception:
        # Storage raises on transport/not-found errors; left uncaught that is
        # an opaque 500 the viewer cannot tell apart from a server bug.
        logger.exception(
            "Model download failed project_id=%d model_id=%d", project_id, model_id
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the IFC file from storage.",
        )
    if row is None:
        raise _not_found(project_id, model_id)
    if local_path is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the IFC file from storage.",
        )
    return FileResponse(
        str(local_path),
        media_type="application/octet-stream",
        filename=row.get("file_name") or f"model-{model_id}.ifc",
    )
