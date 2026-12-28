"""IFC resolution, parsing, and domain summary extraction for BIMGuard_App."""

from __future__ import annotations

from app.logging_config import get_logger

logger = get_logger(__name__)


def extract_ifc(
    models_svc,
    project_id: int,
    selected_theme: str,
    *,
    include_openings: bool,
    include_spaces: bool,
    include_type_definitions: bool,
    log_progress,
    ruleset=None,
) -> dict:
    """Resolve, parse and summarise the project's IFC model.

    Raises:
        ValueError: if the project has no IFC model.
    """
    from bimguard_core.ifc_reader import IFCReader
    from bimguard_core.ifc_reader.ifc_parser import get_schema_compatibility_note

    log_progress(15, "ifc-file-resolution-started")
    ifc_path, improvement_lineage = models_svc.resolve_analysis(project_id)
    ifc_error = None
    elements = []
    ifc_type_counts: dict = {}
    ifc_totals: dict = {}
    is_demo = False
    m2_reader: IFCReader | None = None
    ifc_quality_report: dict = {}
    ifc_quality_warnings: list[str] = []
    ifc_quality_improvements: list[str] = []
    ifc_schema_note: str | None = None
    building_summary: dict = {}
    spatial_checks: dict = {}
    egress_checks: dict = {}

    if not ifc_path:
        raise ValueError("This project has no IFC model attached.")
    if ifc_path:
        try:
            # Open IFC once, then reuse the loaded model for both parsing paths.
            log_progress(20, "ifc-model-loading", source=ifc_path)
            m2_reader = IFCReader(ifc_path, ruleset)
            log_progress(30, "ifc-model-loaded")
            ifc_quality_report = m2_reader.quality_report or {}
            ifc_quality_warnings = m2_reader.quality_warnings or []
            if improvement_lineage is not None:
                persisted_summary = improvement_lineage.get("summary") or {}
                ifc_quality_improvements = list(
                    persisted_summary.get("improvements") or []
                )
                ifc_quality_warnings.insert(
                    0,
                    "Using persisted quality-improved IFC "
                    f"version {improvement_lineage.get('version')} from Projects.",
                )
            ifc_schema_note = get_schema_compatibility_note(m2_reader.ifc_file)
            log_progress(
                31,
                "ifc-quality-inspection-complete",
                warnings=len(ifc_quality_warnings),
                improvements=len(ifc_quality_improvements),
                schema=getattr(m2_reader.ifc_file, "schema", "unknown"),
            )
            log_progress(
                32,
                "building-summary-started",
                checks="storeys,floor-heights,areas,fixtures,qa-flags",
            )
            try:
                building_summary = m2_reader.extract_building_summary()
                log_progress(
                    34,
                    "building-summary-complete",
                    storeys=building_summary.get("storey_count", 0),
                    spaces=building_summary.get("space_count", 0),
                )
            except Exception as exc:
                building_summary = {}
                logger.warning(
                    "Building summary extraction failed project_id=%d error=%s",
                    project_id,
                    exc,
                    exc_info=True,
                )
            log_progress(
                35,
                "spatial-compliance-started",
                checks="daylight-ratio,fire-separation,garage-separation,door-space-connectivity",
            )
            try:
                spatial_checks = m2_reader.extract_spatial_checks()
                log_progress(
                    39,
                    "spatial-compliance-complete",
                    boundaries=spatial_checks.get("has_boundaries", False),
                    spaces=spatial_checks.get("space_count", 0),
                    daylight_results=len(spatial_checks.get("daylight", [])),
                    daylight_failures=sum(
                        1
                        for item in spatial_checks.get("daylight", [])
                        if not item.get("passes") and not item.get("undetermined")
                    ),
                    fire_results=len(spatial_checks.get("fire_separation", [])),
                    fire_failures=sum(
                        1
                        for item in spatial_checks.get("fire_separation", [])
                        if not item.get("passes")
                    ),
                    garage_results=len(spatial_checks.get("garage_separation", [])),
                    door_connections=len(spatial_checks.get("space_connection", [])),
                )
            except Exception as exc:
                spatial_checks = {}
                logger.warning(
                    "Spatial compliance extraction failed project_id=%d error=%s",
                    project_id,
                    exc,
                    exc_info=True,
                )
            log_progress(
                40,
                "egress-compliance-started",
                checks="exterior-exit-count,space-to-exit-travel-distance",
            )
            try:
                egress_checks = m2_reader.extract_egress_checks()
                exit_count = egress_checks.get("exit_count", {})
                travel_results = egress_checks.get("travel_distance", [])
                log_progress(
                    44,
                    "egress-compliance-complete",
                    graph=egress_checks.get("has_graph", False),
                    exterior_doors=exit_count.get("total_exterior_doors", 0),
                    exit_checks=len(exit_count.get("results", [])),
                    travel_checks=len(travel_results),
                    travel_failures=sum(
                        1
                        for item in travel_results
                        if not item.get("passes") and not item.get("undetermined")
                    ),
                )
            except Exception as exc:
                egress_checks = {}
                logger.warning(
                    "Egress compliance extraction failed project_id=%d error=%s",
                    project_id,
                    exc,
                    exc_info=True,
                )
            log_progress(
                47,
                "ifc-domain-data-extracted",
                spatial_checks=len(spatial_checks),
                egress_checks=len(egress_checks),
            )
            ifc_totals = m2_reader.extract_summary_counts(
                include_openings=include_openings,
                include_spaces=include_spaces,
                include_type_definitions=include_type_definitions,
            )

            log_progress(
                50,
                "ifc-summary-complete",
                products=ifc_totals.get("adjusted_products", 0),
            )
        except Exception as exc:
            ifc_error = str(exc)
            log_progress(50, "ifc-processing-failed", error=type(exc).__name__)
            logger.exception("IFC parsing failed project_id=%d", project_id)

    return {
        "ifc_path": ifc_path,
        "ifc_error": ifc_error,
        "elements": elements,
        "ifc_type_counts": ifc_type_counts,
        "ifc_totals": ifc_totals,
        "is_demo": is_demo,
        "m2_reader": m2_reader,
        "ifc_quality_report": ifc_quality_report,
        "ifc_quality_warnings": ifc_quality_warnings,
        "ifc_quality_improvements": ifc_quality_improvements,
        "ifc_schema_note": ifc_schema_note,
        "building_summary": building_summary,
        "spatial_checks": spatial_checks,
        "egress_checks": egress_checks,
    }
