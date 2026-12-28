"""Format analysis results for the API. Filtering and paging are part of spec 11."""

from __future__ import annotations

from app.modules.contracts import (
    AnalysisResultContract,
    AuditIssueContract,
    IssueStatsContract,
)

class AnalysisResultService:
    """Turns analysis output into the API contract."""

    @staticmethod
    def issue_stats(issues: list) -> dict[str, int]:
        """Count ``issues`` by band, keeping data-quality notes out of the totals."""
        stats = dict.fromkeys(("total", "critical", "high", "medium", "low", "data_quality"), 0)
        for issue in issues:
            if getattr(issue, "mechanism", None) == "data_quality":
                stats["data_quality"] += 1
                continue
            stats["total"] += 1
            band = getattr(getattr(issue, "band", None), "value", str(getattr(issue, "band", ""))).lower()
            if band in stats:
                stats[band] += 1
        return stats

    @classmethod
    def format_result(cls, slug: str, project_id: int, result: dict) -> AnalysisResultContract:
        """Format raw analysis result dictionary into strict Pydantic model."""
        raw_issues = result.get("audit_issues", [])
        issues: list[AuditIssueContract] = []
        for i in raw_issues:
            band_val = getattr(i.band, "value", str(i.band)).lower()
            raw_citations = getattr(i, "citations", []) or []
            citations: list[dict[str, str]] = []
            for c in raw_citations:
                if isinstance(c, dict):
                    citations.append({
                        "standard": c.get("standard", ""),
                        "clause": c.get("clause", ""),
                        "reason": c.get("reason", ""),
                    })
                elif hasattr(c, "standard"):
                    citations.append({
                        "standard": getattr(c, "standard", ""),
                        "clause": getattr(c, "clause", ""),
                        "reason": getattr(c, "reason", ""),
                    })

            issues.append(
                AuditIssueContract(
                    id=i.id,
                    element_id=i.element_id,
                    rule_id=i.rule_id,
                    title=i.title,
                    band=band_val,
                    score=getattr(i, "score", 0.0) or 0.0,
                    mechanism=i.mechanism,
                    description=i.description or "",
                    mitigation=i.mitigation or "",
                    assignee_role=getattr(i, "assignee_role", "BIM coordinator") or "BIM coordinator",
                    citations=citations,
                    details=dict(i.metadata) if hasattr(i, "metadata") and i.metadata else {},
                )
            )

        raw_stats = result.get("issue_stats", {})
        stats = IssueStatsContract(
            total=raw_stats.get("total", len([i for i in issues if i.mechanism != "data_quality"])),
            critical=raw_stats.get("critical", 0),
            high=raw_stats.get("high", 0),
            medium=raw_stats.get("medium", 0),
            low=raw_stats.get("low", 0),
            data_quality=raw_stats.get("data_quality", sum(1 for i in issues if i.mechanism == "data_quality")),
        )

        element_count = result.get("ifc_element_count") or len(issues)

        return AnalysisResultContract(
            pipeline="audit",
            project_id=project_id,
            slug=slug,
            element_count=element_count,
            audit_issues=issues,
            issue_stats=stats,
            compliance_error=result.get("compliance_error"),
            compliance_is_demo=result.get("compliance_is_demo", False),
            cached=result.get("cached", False),
            shacl_issues=result.get("shacl_issues", []),
            shacl_error=result.get("shacl_error"),
        )
