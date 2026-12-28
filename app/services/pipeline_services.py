"""Analysis and enhancement services separated by pipeline ownership.

This keeps the read-only compliance analysis lifecycle distinct from any model
enhancement workflow. The analysis service returns immutable results for the
current model, while the enhancement service plans changes against a new model
version without mutating the original IFC source.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class AuditIssue:
    """Immutable compliance finding emitted by the audit pipeline."""

    id: str
    element_id: str
    rule_id: str
    title: str
    band: str
    score: float
    mechanism: str
    description: str
    mitigation: str
    details: dict[str, Any]
    #: ``{"standard", "clause", "reason"}`` records the BCF exporter renders as
    #: its "Standards References" block. Empty when the finding has no source
    #: to cite -- a visible gap rather than an invented reference.
    citations: list[dict[str, str]] = field(default_factory=list)


class AnalysisService:
    """Read-only pipeline for folding DB-backed rule results into an audit."""

    @staticmethod
    def _rule_citations(rule: dict[str, Any]) -> list[dict[str, str]]:
        """Build the citation for a rule from the fields the rule itself stores.

        ``standard`` is the rule's ruleset (or, failing that, its source
        document), ``clause`` its ``reference`` and ``reason`` the ``source_text``
        it was extracted from, with the page number when one is stored. A rule
        with neither a reference nor a source text has nothing to cite and yields
        no citation: an empty list is a visible gap, a guessed clause is a false
        audit trail.
        """
        clause = str(rule.get("rule_ref") or "").strip()
        source_text = " ".join(str(rule.get("source_text") or "").split())
        if not clause and not source_text:
            return []

        standard = str(rule.get("ruleset_id") or "").strip()
        if not standard and rule.get("source_document_id"):
            standard = f"Source document #{rule['source_document_id']}"

        reason = source_text
        page = rule.get("source_page_number")
        if page:
            reason = f"{reason} (page {page})" if reason else f"Page {page}"

        return [{"standard": standard, "clause": clause, "reason": reason}]

    def include_rule_results(
        self,
        audit_result: dict[str, Any],
        rule_results: list[dict[str, Any]],
        *,
        run_id: str,
    ) -> dict[str, Any]:
        """Return a new audit result that also holds the findings of the rule results.

        Failures join ``issues``. Elements that lack the data a rule needs go
        to ``data_quality_issues``, because they violate nothing.
        """
        failures = [
            (rule, failure)
            for rule in rule_results
            if rule.get("status") == "FAIL"
            for failure in rule.get("failures", [])
        ]
        gaps = [(rule, gap) for rule in rule_results for gap in rule.get("missing_elements") or []]
        return {
            **audit_result,
            "issues": [
                *(audit_result.get("issues") or []),
                *(
                    asdict(self._violation(number, rule, failure, run_id))
                    for number, (rule, failure) in enumerate(failures, start=1)
                ),
            ],
            "data_quality_issues": [
                *(audit_result.get("data_quality_issues") or []),
                *(
                    asdict(self._data_gap(number, rule, gap, run_id))
                    for number, (rule, gap) in enumerate(gaps, start=1)
                ),
            ],
        }

    def _violation(
        self, number: int, rule: dict[str, Any], failure: dict[str, Any], run_id: str
    ) -> AuditIssue:
        """Return the finding for an element that breaks a rule."""
        severity = str(rule.get("severity") or "recommended").lower()
        rule_id = str(rule.get("rule_ref") or "DB-RULE")
        return AuditIssue(
            id=f"RULE-{number:04d}",
            element_id=str(failure.get("guid") or "unknown"),
            rule_id=rule_id,
            title=f"[{rule_id}] {str(rule.get('rule_desc') or '')[:80]}",
            band="high" if severity == "mandatory" else "medium",
            score=1.0,
            mechanism="IDS property validation",
            description=str(failure.get("reason") or "Property rule failed"),
            mitigation="Correct the IFC property and re-run the audit.",
            details=self._details(rule, failure, run_id) | {"severity": severity},
            citations=self._rule_citations(rule),
        )

    def _data_gap(self, number: int, rule: dict[str, Any], gap: dict[str, Any], run_id: str) -> AuditIssue:
        """Return the finding for an element that a rule could not check."""
        rule_id = str(rule.get("rule_ref") or "DB-RULE")
        property_name = str(rule.get("property_name") or "the property")
        return AuditIssue(
            id=f"DATA-{number:04d}",
            element_id=str(gap.get("guid") or "unknown"),
            rule_id=rule_id,
            title=f"[{rule_id}] Not checked: no value for {property_name}",
            band="low",
            score=0.0,
            mechanism="data_quality",
            description=str(gap.get("reason") or "property not found"),
            mitigation=f"Add {property_name} to the model and re-run the audit.",
            details=self._details(rule, gap, run_id),
            citations=self._rule_citations(rule),
        )

    @staticmethod
    def _details(rule: dict[str, Any], element: dict[str, Any], run_id: str) -> dict[str, Any]:
        """Return what is known about a finding's rule and element."""
        known = {
            "element_name": element.get("element_name"),
            "element_type": element.get("element_type"),
            "storey": element.get("storey"),
            "value_source": (element.get("property_confidence") or {}).get("label"),
            "warnings": [
                *(element.get("data_quality_warnings") or []),
                *(element.get("scope_undetermined") or []),
            ],
        }
        return {
            "run_id": run_id,
            "ruleset_id": rule.get("ruleset_id"),
            "property_name": rule.get("property_name"),
            "target": rule.get("target"),
            "position_mm": element.get("position_mm"),
            **{key: value for key, value in known.items() if value not in (None, "", "—", [])},
        }


@dataclass(frozen=True)
class EnhancementPlanItem:
    """Versioned model enhancement request for a single element."""

    element_id: str
    changes: dict[str, Any]


class EnhancementArtifactStorage(Protocol):
    """Storage operations required by the enhancement pipeline."""

    def materialize_local_path(self, reference: str) -> Path | None:
        """Materialize an immutable source artifact for local processing."""

    def save_upload(self, filename: str, content: bytes, subdir: str) -> str:
        """Persist a generated artifact and return its durable reference."""


class ModelLineageLedger(Protocol):
    """Persistence operations required to record model lineage."""

    def find_by_source_sha256(
        self, project_id: int, source_sha256: str
    ) -> dict[str, Any] | None:
        """Return the persisted enhancement for identical source content."""

    def allocate_next_version(self, project_id: int) -> int:
        """Atomically reserve and return the next project model version."""

    def record(
        self,
        *,
        project_id: int,
        source_reference: str,
        source_sha256: str,
        source_version: int,
        output_reference: str,
        version: int,
        summary: dict[str, Any],
    ) -> dict[str, Any]:
        """Record one immutable source-to-output enhancement edge."""


class EnhancementService:
    """Plan and execute enhancements against a new model version."""

    def __init__(
        self,
        *,
        storage: EnhancementArtifactStorage | None = None,
        lineage_ledger: ModelLineageLedger | None = None,
        improver: Callable[[str, str], dict[str, Any]] | None = None,
    ) -> None:
        """Initialize optional execution dependencies for explicit injection."""
        self._storage = storage
        self._lineage_ledger = lineage_ledger
        self._improver = improver

    def plan(
        self, elements: list[Any], *, changes: dict[str, Any] | None = None, version: int = 1
    ) -> dict[str, Any]:
        """Produce a planned enhancement set without mutating the input model."""
        effective_changes = changes or {}
        items: list[dict[str, Any]] = []
        for element in elements:
            element_id = str(
                getattr(element, "GlobalId", None)
                or getattr(element, "global_id", None)
                or getattr(element, "id", "unknown")
            )
            items.append({
                "element_id": element_id,
                "changes": dict(effective_changes),
            })
        return {
            "pipeline": "enhancement",
            "version": version,
            "items": items,
        }

    def execute(self, *, project_id: int, source_reference: str) -> dict[str, Any]:
        """Generate, store, and ledger a new IFC version without changing its source."""
        if self._storage is None or self._lineage_ledger is None or self._improver is None:
            raise RuntimeError("enhancement execution dependencies are not configured")

        source_path = self._storage.materialize_local_path(source_reference)
        if source_path is None:
            raise FileNotFoundError(f"Unable to materialize source IFC: {source_reference}")

        source_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
        existing = self._lineage_ledger.find_by_source_sha256(project_id, source_sha256)
        if existing is not None:
            return {
                "pipeline": "enhancement",
                "project_id": project_id,
                "version": int(existing.get("version") or 0),
                "source_reference": str(existing.get("source_reference") or source_reference),
                "source_sha256": source_sha256,
                "output_reference": str(existing.get("output_reference") or ""),
                "summary": dict(existing.get("summary") or {}),
                "lineage": existing,
                "reused": True,
            }

        version = self._lineage_ledger.allocate_next_version(project_id)
        with TemporaryDirectory(prefix="bim-guard-enhancement-") as temp_dir:
            output_name = f"{source_path.stem}_v{version}.ifc"
            output_path = Path(temp_dir) / output_name
            summary = self._sanitize_summary(
                self._improver(str(source_path), str(output_path)),
                output_name=output_name,
            )
            output_reference = self._storage.save_upload(
                output_name,
                output_path.read_bytes(),
                f"enhancements/{project_id}",
            )

        lineage = self._lineage_ledger.record(
            project_id=project_id,
            source_reference=source_reference,
            source_sha256=source_sha256,
            source_version=0,
            output_reference=output_reference,
            version=version,
            summary=summary,
        )
        return {
            "pipeline": "enhancement",
            "project_id": project_id,
            "version": version,
            "source_reference": source_reference,
            "source_sha256": source_sha256,
            "output_reference": output_reference,
            "summary": summary,
            "lineage": lineage,
            "reused": False,
        }

    @staticmethod
    def _sanitize_summary(summary: dict[str, Any], *, output_name: str) -> dict[str, Any]:
        """Remove ephemeral local paths before persisting enhancement metadata."""
        sanitized = dict(summary)
        improvements = sanitized.get("improvements")
        if isinstance(improvements, list):
            sanitized["improvements"] = [
                str(item)
                for item in improvements
                if not str(item).startswith("Improved file saved:")
            ]
        sanitized["generated_filename"] = output_name
        return sanitized


class PipelineOrchestratorService:
    """Service facade wrapping workflow execution for UI routes."""

    _workflow_instance: Any = None

    @classmethod
    def register_workflow(cls, workflow: Any) -> None:
        """Register the configured application workflow instance (set by bootstrap)."""
        cls._workflow_instance = workflow

    @classmethod
    def orchestrate_workflow(
        cls,
        project_id: int = 1,
        doc_ids: list[int] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute complete application workflow and return summary payload."""
        if cls._workflow_instance is None:
            raise RuntimeError(
                "PipelineOrchestratorService workflow is not registered; initialize ApplicationContainer first."
            )
        return cls._workflow_instance.orchestrate_workflow(
            project_id=project_id, doc_ids=doc_ids or [], **kwargs
        )

    @staticmethod
    def iter_csv_summary(results: list[dict[str, Any]]):
        """Stream CSV compliance summary rows."""
        from app.modules.reporter import ComplianceReporter

        return ComplianceReporter().iter_csv_summary(results)

    @staticmethod
    def generate_bcf_zip(results: list[dict[str, Any]]) -> bytes:
        """Generate BCF zip file bytes from compliance results."""
        from app.modules.reporter import ComplianceReporter

        return ComplianceReporter().generate_bcf_zip(results)

    @staticmethod
    def get_ifc_graph(
        ifc_file_path: str | Path, violations: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Generate element hierarchy graph payload."""
        from bimguard_core.ifc_reader.ifc_graph import render_ifc_graph

        return render_ifc_graph(ifc_file_path, violations=violations)

    @staticmethod
    def run_comparator_check(elements: list[Any], rules: list[Any]) -> list[dict[str, Any]]:
        """Run comparator rule evaluation against element properties."""
        from app.modules.comparator import ComplianceComparator

        comparator = ComplianceComparator()
        return comparator.check_compliance(elements, rules)

    @staticmethod
    def validate_metadata(extraction: dict[str, Any]) -> list[dict[str, Any]]:
        """Validate metadata extraction payload via comparator."""
        from app.modules.comparator import ComplianceComparator

        return ComplianceComparator().validate_metadata(extraction)

    @staticmethod
    def render_visual_report(compliance: list[dict[str, Any]]) -> dict[str, Any]:
        """Render visual report summary via reporter module."""
        from app.modules.reporter import ComplianceReporter

        return ComplianceReporter().render_visual_report(compliance)


def enhance_model(
    elements: list[Any],
    *,
    changes: dict[str, Any] | None = None,
    version: int = 1,
    service: EnhancementService | None = None,
) -> dict[str, Any]:
    """Explicit versioned enhancement entry point for Phase 1 model improvement work."""
    enhancement_service = service or EnhancementService()
    return enhancement_service.plan(elements, changes=changes, version=version)


def execute_model_enhancement(
    *,
    project_id: int,
    source_reference: str,
    service: EnhancementService | None = None,
) -> dict[str, Any]:
    """Execute the production enhancement pipeline with repository dependencies."""
    if service is None:
        from bimguard_core.ifc_reader.ifc_quality.improver import improve_ifc_file

        from app.services.model_lineage import SupabaseModelLineageRepository
        from app.services.object_storage import ObjectStorage

        service = EnhancementService(
            storage=ObjectStorage(),
            lineage_ledger=SupabaseModelLineageRepository(),
            improver=improve_ifc_file,
        )
    return service.execute(
        project_id=project_id,
        source_reference=source_reference,
    )
