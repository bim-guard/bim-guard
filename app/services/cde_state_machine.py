"""
CDE State Machine Enforcement Engine.

Controls transitions across standard ISO 19650 CDE workflow states:
- WIP -> SHARED: Requires 0 critical compliance/clash violations and 100% IDS check pass.
  ISO container naming is checked but only reported as a warning.
- SHARED -> PUBLISHED: Requires explicit lead appointed party approval.
- PUBLISHED -> ARCHIVED: Standard archival lifecycle.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from app.logging_config import get_logger
from app.modules.contracts import CDEState
from app.modules.document_parsing.iso_validator import ISO19650Validator
from app.services.model_lineage import SupabaseModelLineageRepository
from app.services.naming_config_service import NamingConfigService
from app.services.projects_service import ProjectsService
from app.utils import invalidate_cache, now_iso_utc

logger = get_logger(__name__)


def _validate_container_filename(filename: str, *, project_id: int | None, naming_config: NamingConfigService) -> tuple[bool, list[str]]:
    """Validate a container filename, preferring a project's configured naming convention.

    Falls back to the default ISO 19650 7-field regex (`ISO19650Validator`)
    when the project has no saved `project_naming_config` row, or when
    `project_id` is unknown -- e.g. a bare filename check with no project
    context. This is what actually makes a project's naming-config-API
    choice the one Gate 1 enforces, instead of Gate 1 always enforcing the
    default scheme regardless of what a project configured.
    """
    if project_id is not None:
        config = naming_config.get_for_project(project_id)
        if config.get("is_configured"):
            is_valid, _fields, errors = naming_config.validate_name(config, filename)
            return is_valid, errors

    result = ISO19650Validator.validate_filename(filename)
    return result.is_valid, result.errors


class TransitionResult(NamedTuple):
    allowed: bool
    reason: str
    target_state: CDEState
    #: Non-blocking findings, e.g. a container name outside the naming
    #: convention. They never change ``allowed``.
    warnings: tuple[str, ...] = ()


class CDEStateMachine:
    """Enforces ISO 19650 CDE state transition rules and audit logging."""

    def __init__(
        self,
        *,
        projects_service: ProjectsService | None = None,
        lineage_repo: SupabaseModelLineageRepository | None = None,
        naming_config_service: NamingConfigService | None = None,
        audit_log_service: Any | None = None,
    ) -> None:
        self._projects = projects_service if projects_service is not None else ProjectsService()
        self._lineage = lineage_repo if lineage_repo is not None else SupabaseModelLineageRepository()
        self._naming_config = naming_config_service if naming_config_service is not None else NamingConfigService()
        self._audit_log = audit_log_service

    @staticmethod
    def evaluate_transition(
        current_state: str | CDEState,
        target_state: str | CDEState,
        *,
        filename: str = "",
        project_id: int | None = None,
        naming_config_service: NamingConfigService | None = None,
        critical_issues_count: int = 0,
        ids_check_passed: bool = True,
        is_approved: bool = False,
        approved_by: str = "",
    ) -> TransitionResult:
        """Evaluate whether a requested CDE state transition satisfies ISO 19650 gateway rules.

        `project_id` lets the WIP -> SHARED filename check enforce a
        project's own configured naming convention (`project_naming_config`)
        when one has been set up, instead of always enforcing the default
        7-field scheme regardless of what the project chose.
        """
        cur = CDEState(current_state) if isinstance(current_state, str) else current_state
        tgt = CDEState(target_state) if isinstance(target_state, str) else target_state

        if cur == tgt:
            return TransitionResult(allowed=True, reason="State unchanged", target_state=tgt)

        # WIP -> SHARED Gateway
        if cur == CDEState.WIP and tgt == CDEState.SHARED:
            # Container naming is reported, not enforced: the parsed fields are
            # metadata only, and BIM-Guard's own outputs do not follow the
            # convention either, so a non-compliant name must not block sharing.
            warnings: tuple[str, ...] = ()
            if filename:
                is_valid, errors = _validate_container_filename(
                    filename,
                    project_id=project_id,
                    naming_config=naming_config_service or NamingConfigService(),
                )
                if not is_valid:
                    warnings = (f"ISO 19650 container naming not followed: {'; '.join(errors)}",)
            if critical_issues_count > 0:
                return TransitionResult(
                    allowed=False,
                    reason=f"Cannot transition to SHARED: {critical_issues_count} critical compliance issues unresolved.",
                    target_state=tgt,
                    warnings=warnings,
                )
            if not ids_check_passed:
                return TransitionResult(
                    allowed=False,
                    reason="Cannot transition to SHARED: buildingSMART IDS / LOIN verification failed.",
                    target_state=tgt,
                    warnings=warnings,
                )
            return TransitionResult(
                allowed=True,
                reason="WIP to SHARED requirements satisfied.",
                target_state=tgt,
                warnings=warnings,
            )

        # SHARED -> PUBLISHED Gateway
        if cur == CDEState.SHARED and tgt == CDEState.PUBLISHED:
            if not is_approved and not approved_by.strip():
                return TransitionResult(
                    allowed=False,
                    reason="Cannot transition to PUBLISHED: Explicit Lead Appointed Party approval is required.",
                    target_state=tgt,
                )
            return TransitionResult(allowed=True, reason="Lead Appointed Party approval granted for PUBLISHED.", target_state=tgt)

        # SHARED/PUBLISHED -> ARCHIVED Gateway
        if tgt == CDEState.ARCHIVED:
            return TransitionResult(allowed=True, reason="Transition to ARCHIVED permitted.", target_state=tgt)

        # Allow rollback to WIP from SHARED if needed for remediation
        if cur == CDEState.SHARED and tgt == CDEState.WIP:
            return TransitionResult(allowed=True, reason="Returned to WIP for revision/remediation.", target_state=tgt)

        return TransitionResult(
            allowed=False,
            reason=f"Invalid state transition requested from {cur.value} to {tgt.value}",
            target_state=tgt,
        )

    def transition_project(
        self,
        project_id: int,
        target_state: str | CDEState,
        *,
        actor: str = "Lead Appointed Party",
        actor_id: str = "",
        actor_email: str | None = None,
        filename: str = "",
        critical_issues_count: int = 0,
        ids_check_passed: bool = True,
        approved_by: str = "",
        approver_label: str = "",
        expected_state: str | CDEState | None = None,
    ) -> dict[str, Any]:
        """Execute an atomic CDE state transition for a project record."""
        project = self._projects.get_project(project_id)
        if not project:
            raise ValueError(f"Project with ID {project_id} not found")

        current_state = str(project.get("cde_state") or CDEState.WIP.value)
        if expected_state is not None:
            exp_val = expected_state.value if isinstance(expected_state, CDEState) else str(expected_state)
            if current_state != exp_val:
                raise ValueError(
                    f"CDE state conflict: expected {exp_val}, found {current_state}"
                )

        if not filename and project.get("ifc_file_path"):
            filename = project["ifc_file_path"]

        res = self.evaluate_transition(
            current_state,
            target_state,
            filename=filename,
            project_id=project_id,
            naming_config_service=self._naming_config,
            critical_issues_count=critical_issues_count,
            ids_check_passed=ids_check_passed,
            approved_by=approved_by or project.get("cde_approved_by", ""),
            is_approved=bool(approved_by or project.get("cde_approved_by")),
        )

        if not res.allowed:
            raise ValueError(res.reason)
        for warning in res.warnings:
            logger.warning("CDE transition warning project_id=%d: %s", project_id, warning)

        tgt = res.target_state.value
        audit_meta = {
            "from_state": current_state,
            "to_state": tgt,
            "approved_by": approved_by,
            "approver_label": approver_label,
            "critical_issues_count": critical_issues_count,
            "ids_check_passed": ids_check_passed,
            "reason": res.reason,
            "warnings": list(res.warnings),
        }

        if not self._try_atomic_rpc(
            entity_type="project",
            entity_id=project_id,
            expected_state=current_state,
            target_state=tgt,
            actor_id=actor_id or actor,
            actor_email=actor_email,
            approved_by=approved_by,
            organization_id=project.get("organization_id"),
            metadata=audit_meta,
        ):
            # Strict audit before state mutation when running on in-memory/adapter fallback
            if self._audit_log is not None:
                self._audit_log.record(
                    actor_id=actor_id or actor,
                    actor_email=actor_email,
                    organization_id=project.get("organization_id"),
                    action="cde.transition",
                    resource_type="project",
                    resource_id=str(project_id),
                    metadata=audit_meta,
                    strict=True,
                )

            updates: dict[str, Any] = {"cde_state": tgt, "updated_at": now_iso_utc()}
            if approved_by:
                updates["cde_approved_by"] = approved_by
                updates["cde_approved_at"] = now_iso_utc()

            self._projects._projects.update(updates=updates, pk_values=project_id)

        invalidate_cache(f"bimguard:projects:item:project_id={project_id}")
        invalidate_cache("bimguard:projects:list")

        self._lineage.record_cde_transition(
            project_id=project_id,
            from_state=current_state,
            to_state=tgt,
            actor=actor,
            metrics={
                "critical_issues_count": critical_issues_count,
                "ids_check_passed": ids_check_passed,
                "approved_by": approved_by,
                "approver_label": approver_label,
                "reason": res.reason,
                "warnings": list(res.warnings),
            },
        )

        return self._projects.get_project(project_id) or {}

    def _try_atomic_rpc(
        self,
        *,
        entity_type: str,
        entity_id: int,
        expected_state: str,
        target_state: str,
        actor_id: str,
        actor_email: str | None,
        approved_by: str,
        organization_id: int | None,
        metadata: dict[str, Any],
    ) -> bool:
        """Invoke Postgres ``transition_cde_state`` RPC when backed by live Supabase."""
        client = getattr(self._projects._projects, "_client", None)
        if client is None or type(client).__name__ == "_MemoryClient" or not hasattr(client, "rpc"):
            return False
        client.rpc(
            "transition_cde_state",
            {
                "p_entity_type": entity_type,
                "p_entity_id": entity_id,
                "p_expected_state": expected_state,
                "p_target_state": target_state,
                "p_actor_id": actor_id,
                "p_actor_email": actor_email,
                "p_approved_by": approved_by or None,
                "p_organization_id": organization_id,
                "p_metadata": metadata,
            },
        ).execute()
        return True
