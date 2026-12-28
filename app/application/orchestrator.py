"""orchestrator.py.

Application-level orchestrator used by the web routes: BIMGuard_App below
provides orchestrate_workflow() for running IFC + compliance analysis for a
project.

``orchestrate_workflow`` is decomposed into private helper methods, one per
phase (project/document loading, IFC extraction, theme compliance, rule
compliance, audit merge). Each helper takes its inputs as explicit parameters
and returns its results rather than reading/writing ``self`` state, because
``BIMGuard_App`` is a container-wired singleton (see app/bootstrap.py) that
concurrent requests can call at once -- instance attributes would race across
those calls the way locals never do.

Collaborators (``ProjectsService``, ``ModelsService``, ``DocumentService``,
``RuleService``, ``AnalysisService``) are constructor-injected, mirroring
``ModelsService.__init__``'s own shape: each is keyword-only and optional,
defaulting to a real instance when omitted so ``BIMGuard_App()`` still works
standalone (tests, ad-hoc scripts) without reaching for the container.
"""

from __future__ import annotations

import time
from typing import Any

from app.logging_config import get_logger

logger = get_logger(__name__)


class BIMGuard_App:
    """Application-level orchestrator used by the web routes.

    Provides orchestrate_workflow() for full IFC + compliance analysis.
    """

    def __init__(
        self,
        *,
        projects_service=None,
        models_service=None,
        documents_service=None,
        rules_service=None,
        analysis_service=None,
        triplestore_service=None,
        graph_service=None,
    ) -> None:
        """Initialize with explicit dependency injection, defaulting to real instances."""
        self._projects_service = projects_service
        self._models_service = models_service
        self._documents_service = documents_service
        self._rules_service = rules_service
        self._analysis_service = analysis_service
        self._triplestore_service = triplestore_service
        self._graph_service = graph_service

    def orchestrate_workflow(
        self,
        project_id: int,
        doc_ids: list[int],
        analysis_theme: str = "Architecture",
        rule_folder: str | list[str] = "",
        include_openings: bool = True,
        include_spaces: bool = True,
        include_type_definitions: bool = False,
        enable_shacl: bool = False,
        enable_arch_engines: bool = False,
        enable_graph: bool = False,
    ) -> dict:
        """Run the full analysis pipeline for a project.

        1. Load project + documents from DB
        2. Load and parse the IFC file once (or use synthetic demo data)
        3. Run architectural compliance checks
        4. Return a unified result dict consumed by the analyze route

        ``enable_shacl`` (default False) opts into an additional, independent
        SHACL validation side-channel (see ``_run_shacl_compliance``) that
        surfaces findings under the returned ``shacl_issues``/``shacl_error``
        keys without altering ``rule_compliance`` or ``audit_issues``:
        existing callers see no behaviour change.

        ``enable_arch_engines`` (default False) similarly opts into running
        the registered ``ARCH-EGRESS-001``/``ARCH-SPATIAL-001``
        ``RuleEvaluator`` engines (see ``_run_arch_engine_compliance``) over
        the egress/spatial records this method already computes, surfacing
        findings under ``arch_engine_issues``/``arch_engine_error`` -- again
        without altering any existing key.

        ``enable_graph`` (default False) opts into the theme-agnostic graph
        intelligence side-channel (see ``_run_graph_intelligence``): the
        existing ``graph_summary``/centrality output plus the registered
        ``GRAPH-TOPOLOGY-001`` ``RuleEvaluator`` run over orphan elements found
        in that same graph, surfacing findings under
        ``graph_engine_issues``/``graph_engine_error`` -- again purely
        additive.
        """
        from app.services.documents_service import DocumentService
        from app.services.models_service import ModelsService
        from app.services.pipeline_services import AnalysisService
        from app.services.projects_service import ProjectsService
        from app.services.rule_packs import active_ruleset
        from app.services.rules_service import RuleService

        started_at = time.monotonic()

        def log_progress(percentage: int, step: str, **details) -> None:
            detail_text = " ".join(f"{key}={value}" for key, value in details.items())
            logger.info(
                "Analysis progress project_id=%d theme=%s progress=%d%% step=%s elapsed=%.2fs%s",
                project_id,
                selected_theme,
                percentage,
                step,
                time.monotonic() - started_at,
                f" {detail_text}" if detail_text else "",
            )

        projects_svc = self._projects_service if self._projects_service is not None else ProjectsService()
        models_svc = (
            self._models_service
            if self._models_service is not None
            else ModelsService(project_mirror=projects_svc)
        )
        documents_svc = (
            self._documents_service if self._documents_service is not None else DocumentService()
        )
        rules_svc = self._rules_service if self._rules_service is not None else RuleService()
        analysis_svc = (
            self._analysis_service if self._analysis_service is not None else AnalysisService()
        )
        selected_theme = RuleService.normalize_theme(analysis_theme)
        rule_folders = RuleService.normalize_ruleset_ids(rule_folder)
        rule_folder = ", ".join(rule_folders)
        log_progress(0, "request-started", documents=len(doc_ids), rule_folder=rule_folder or "all")
        logger.info(
            "Starting compliance workflow project_id=%d theme=%s documents=%d rule_folder=%s",
            project_id,
            selected_theme,
            len(doc_ids),
            rule_folder or "all",
        )

        project = self._load_project(projects_svc, project_id, log_progress)
        if project is None:
            return {"error": f"Project {project_id} not found."}

        documents = self._load_documents(documents_svc, doc_ids, log_progress)

        ruleset = active_ruleset(rules_svc, rule_folders)
        try:
            ifc = self._extract_ifc(
                models_svc,
                project_id,
                selected_theme,
                include_openings=include_openings,
                include_spaces=include_spaces,
                include_type_definitions=include_type_definitions,
                log_progress=log_progress,
                ruleset=ruleset,
            )
        except ValueError as exc:
            return {"error": str(exc)}

        theme_result = self._run_theme_compliance(
            selected_theme, ifc["elements"], ifc["ifc_path"], project_id, log_progress
        )

        arch_engine_issues, arch_engine_error = self._run_arch_engine_compliance(
            enable_arch_engines=enable_arch_engines,
            ifc=ifc,
            project_id=project_id,
            log_progress=log_progress,
            ruleset=ruleset,
        )

        graph_summary, graph_engine_issues, graph_engine_error = (
            self._run_graph_intelligence(
                ifc.get("m2_reader"), project_id, graph_service=self._graph_service
            )
            if enable_graph
            else (None, [], None)
        )

        rule_result = self._run_rule_compliance(
            rules_svc,
            rule_folders,
            selected_theme,
            ifc,
            project_id,
            log_progress,
            enable_shacl=enable_shacl,
            triplestore_service=self._triplestore_service,
        )

        if rule_result["rule_compliance"]:
            self._merge_audit_results(
                analysis_svc,
                theme_result,
                rule_result["rule_compliance"],
                project_id,
                log_progress,
            )

        # Persist compliance verdicts and causal lineage into graph database if wired
        if self._graph_service is not None and theme_result.get("audit_issues"):
            try:
                from app.services.compliance_decision_graph import ingest_compliance_verdicts

                ingest_compliance_verdicts(
                    self._graph_service,
                    str(project_id),
                    theme_result["audit_issues"],
                )
            except Exception as graph_verdict_exc:
                logger.debug("Failed saving compliance decision graph for project %d: %s", project_id, graph_verdict_exc)

        ifc_element_count = int(ifc["ifc_totals"].get("adjusted_products", 0))

        log_progress(
            100,
            "analysis-complete",
            elements=ifc_element_count,
            rule_results=len(rule_result["rule_compliance"]),
        )
        logger.info(
            "Compliance workflow complete project_id=%d elements=%d MEP_results=%d rule_results=%d demo=%s",
            project_id,
            ifc_element_count,
            len(theme_result["compliance_results"]),
            len(rule_result["rule_compliance"]),
            ifc["is_demo"],
        )

        return {
            "project": project,
            "analysis_theme": selected_theme,
            "rule_folder": rule_folder,
            "rule_folders": rule_folders,
            "ifc_element_count": ifc_element_count,
            "ifc_type_counts": ifc["ifc_type_counts"],
            "ifc_totals": ifc["ifc_totals"],
            "ifc_error": ifc["ifc_error"],
            "source_files": self._source_files(models_svc, project_id),
            "ifc_quality_report": ifc["ifc_quality_report"],
            "ifc_quality_warnings": ifc["ifc_quality_warnings"],
            "ifc_quality_improvements": ifc["ifc_quality_improvements"],
            "ifc_schema_note": ifc["ifc_schema_note"],
            "documents": documents,
            "compliance_results": theme_result["compliance_results"],
            "audit_issues": theme_result["audit_issues"],
            "data_quality_issues": theme_result["data_quality_issues"],
            "audit_source_sha256": theme_result["audit_source_sha256"],
            "cost_impact": theme_result["cost_impact"],
            "issue_stats": theme_result["issue_stats"],
            "compliance_is_demo": ifc["is_demo"],
            "bcf_project_id": project_id,
            "compliance_error": theme_result["compliance_error"],
            "rule_validations": rule_result["rule_validations"],
            # Module 4 results
            "rule_compliance": rule_result["rule_compliance"],
            "rule_compliance_summary": rule_result["rule_compliance_summary"],
            "rule_compliance_error": rule_result["rule_compliance_error"],
            # Opt-in SHACL side-channel (see enable_shacl / _run_shacl_compliance) --
            # empty unless a caller explicitly passed enable_shacl=True.
            "shacl_issues": rule_result["shacl_issues"],
            "shacl_error": rule_result["shacl_error"],
            # Opt-in engine_registry side-channel (see enable_arch_engines /
            # _run_arch_engine_compliance) -- empty unless a caller explicitly
            # passed enable_arch_engines=True.
            "arch_engine_issues": arch_engine_issues,
            "arch_engine_error": arch_engine_error,
            "building_summary": ifc["building_summary"],
            "spatial_checks": ifc["spatial_checks"],
            "egress_checks": ifc["egress_checks"],
            # Opt-in graph intelligence side-channel (see enable_graph /
            # _run_graph_intelligence) -- empty/None unless a caller explicitly
            # passed enable_graph=True.
            "graph_summary": graph_summary,
            "graph_engine_issues": graph_engine_issues,
            "graph_engine_error": graph_engine_error,
        }

    @staticmethod
    def _load_project(projects_svc, project_id: int, log_progress) -> dict | None:
        """Fetch the project row, or None if it does not exist."""
        project = projects_svc.get_project(project_id)
        if project is None:
            log_progress(5, "project-not-found")
            logger.warning("Compliance workflow project not found project_id=%d", project_id)
            return None
        log_progress(5, "project-loaded", project_name=project.get("name", ""))
        return project

    @staticmethod
    def _load_documents(documents_svc, doc_ids: list[int], log_progress) -> list[dict]:
        """Fetch and summarise the requested documents, skipping any that are missing."""
        documents = []
        for doc_id in doc_ids:
            doc = documents_svc.get_document(doc_id)
            if doc is None:
                continue
            text = documents_svc.get_document_text(doc)
            documents.append(
                {
                    "filename": doc.get("filename", ""),
                    "section_count": len([line for line in text.splitlines() if line.strip()]),
                }
            )
        log_progress(10, "documents-loaded", loaded=len(documents), requested=len(doc_ids))
        return documents

    @staticmethod
    def _source_files(models_svc, project_id: int) -> list[str]:
        """Return the file name of the analysed model, if it is known."""
        model = models_svc.get_primary(project_id) or {}
        return [model["file_name"]] if model.get("file_name") else []

    @staticmethod
    def _extract_ifc(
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
        """Resolve, parse and summarise the project's IFC model."""
        from app.application.orchestrator_ifc import extract_ifc

        return extract_ifc(
            models_svc,
            project_id,
            selected_theme,
            include_openings=include_openings,
            include_spaces=include_spaces,
            include_type_definitions=include_type_definitions,
            log_progress=log_progress,
            ruleset=ruleset,
        )

    @staticmethod
    def _run_theme_compliance(
        selected_theme: str, elements: list, ifc_path, project_id: int, log_progress
    ) -> dict:
        """Return the empty compliance envelope for a theme with no pipeline of its own.

        Architecture's findings come from ``_run_rule_compliance`` and the
        registered ARCH-* engines, not from this method, so it always reports
        "skipped" rather than branching on the theme.
        """
        log_progress(65, "theme-compliance-skipped")
        return {
            "compliance_results": [],
            "compliance_error": None,
            "cost_impact": None,
            "issue_stats": {},
            "audit_issues": [],
            "data_quality_issues": [],
            "audit_source_sha256": None,
        }

    @staticmethod
    def _run_rule_compliance(
        rules_service,
        rule_folders: list[str],
        selected_theme: str,
        ifc: dict,
        project_id: int,
        log_progress,
        *,
        enable_shacl: bool = False,
        triplestore_service=None,
    ) -> dict:
        """Run the Module 2 -> 4 -> 5 rule-based compliance pipeline.

        Mutates ``ifc["ifc_type_counts"]`` in place when a rule's target class
        was not already counted, matching the original inline behaviour.
        """
        m2_reader = ifc["m2_reader"]
        ifc_error = ifc["ifc_error"]
        ifc_type_counts = ifc["ifc_type_counts"]

        rule_compliance: list[dict] = []
        rule_compliance_summary: dict = {}
        rule_compliance_error: str | None = None
        rule_validations: list[dict] = []  # kept for backward-compat
        # Pre-declared (not just assigned in the try below) so a failure
        # before this point still leaves a bound, empty list for
        # _run_shacl_compliance() to read after the except clause, instead of
        # raising UnboundLocalError.
        library_rules: list[dict] = []

        try:
            from app.modules.comparator import ComplianceComparator
            from app.modules.reporter import ComplianceReporter

            if rule_folders:
                # Each selected ruleset is loaded and checked as-is; rules from
                # different rulesets are never merged or reconciled, and every
                # result keeps its own ruleset_id.
                library_rules = [
                    rule for folder in rule_folders for rule in rules_service.list_by_ruleset(folder)
                ]
            else:
                library_rules = rules_service.list_by_theme(selected_theme)
            log_progress(70, "rules-loaded", rules=len(library_rules))
            for rule_index, rule in enumerate(library_rules, start=1):
                logger.info(
                    "Selected ARCH rule=%d/%d reference=%s target=%s property=%s operator=%s check_value=%r min=%r max=%r unit=%s severity=%s",
                    rule_index,
                    len(library_rules),
                    rule.get("reference") or rule.get("id") or "unknown",
                    rule.get("target_ifc_class") or "missing",
                    rule.get("property_name") or "none",
                    rule.get("operator") or "missing",
                    rule.get("check_value"),
                    rule.get("value_min"),
                    rule.get("value_max"),
                    rule.get("unit") or "none",
                    rule.get("severity") or "mandatory",
                )

            # Basic element-presence check (legacy rule_validations card)
            for rule in library_rules:
                target = rule.get("target_ifc_class", "")
                if target not in ifc_type_counts and m2_reader and not ifc_error:
                    try:
                        ifc_type_counts[target] = len(m2_reader.ifc_file.by_type(target))
                    except Exception:
                        ifc_type_counts[target] = 0
                count = ifc_type_counts.get(target, 0)
                rule_validations.append(
                    {
                        "reference": rule.get("reference", "—"),
                        "description": rule.get("description", ""),
                        "rule_type": rule.get("rule_type", ""),
                        "target_ifc_class": target,
                        "element_count": count,
                        "status": "present" if count > 0 else "not_found",
                    }
                )

            # Full Module 2 → 4 → 5 compliance pipeline (only when IFC file exists)
            if m2_reader and not ifc_error and library_rules:
                log_progress(75, "rule-data-extraction-started", rules=len(library_rules))
                _compliance_started_at = time.perf_counter()
                extraction = m2_reader.extract_for_compliance(library_rules)
                log_progress(82, "rule-validation-started", extracted=len(extraction))
                rule_compliance = ComplianceComparator().validate_metadata(extraction)
                compliance_duration_seconds = time.perf_counter() - _compliance_started_at
                for rule_index, result in enumerate(rule_compliance, start=1):
                    logger.info(
                        "Rule validation result=%d/%d reference=%s check=%s.%s operator=%s threshold=%r range=%r..%r unit=%s status=%s elements=%d passed=%d failed=%d missing=%d",
                        rule_index,
                        len(rule_compliance),
                        result.get("rule_ref") or result.get("rule_id") or "unknown",
                        result.get("target") or "unknown",
                        result.get("property_name") or "none",
                        result.get("operator") or "unknown",
                        result.get("check_value"),
                        result.get("value_min"),
                        result.get("value_max"),
                        result.get("unit") or "none",
                        result.get("status") or "unknown",
                        result.get("total_count", 0),
                        result.get("pass_count", 0),
                        result.get("fail_count", 0),
                        result.get("missing_count", 0),
                    )
                log_progress(90, "report-generation-started", results=len(rule_compliance))
                rule_compliance_summary = ComplianceReporter().render_visual_report(
                    rule_compliance, duration_seconds=compliance_duration_seconds
                )
                logger.info(
                    "Compliance report summary project_id=%d total_rules=%d passed=%d failed=%d missing_data=%d no_elements=%d mandatory_failed=%d pass_rate=%s%% targets=%s",
                    project_id,
                    rule_compliance_summary.get("total_rules", 0),
                    rule_compliance_summary.get("passed", 0),
                    rule_compliance_summary.get("failed", 0),
                    rule_compliance_summary.get("missing_data", 0),
                    rule_compliance_summary.get("no_elements", 0),
                    rule_compliance_summary.get("mandatory_failed", 0),
                    rule_compliance_summary.get("pass_rate", 0),
                    rule_compliance_summary.get("by_target", {}),
                )
            else:
                log_progress(
                    90,
                    "rule-compliance-skipped",
                    has_ifc=bool(m2_reader),
                    ifc_error=bool(ifc_error),
                    rules=len(library_rules),
                )

        except Exception as exc:
            rule_compliance_error = str(exc)
            log_progress(90, "rule-compliance-failed", error=type(exc).__name__)
            logger.exception("Rule-based compliance checks failed project_id=%d", project_id)

        shacl_issues, shacl_error = BIMGuard_App._run_shacl_compliance(
            enable_shacl=enable_shacl,
            m2_reader=m2_reader,
            ifc_error=ifc_error,
            library_rules=library_rules,
            project_id=project_id,
            log_progress=log_progress,
            egress_checks=ifc.get("egress_checks"),
            triplestore_service=triplestore_service,
        )

        return {
            "rule_validations": rule_validations,
            "rule_compliance": rule_compliance,
            "rule_compliance_summary": rule_compliance_summary,
            "rule_compliance_error": rule_compliance_error,
            "shacl_issues": shacl_issues,
            "shacl_error": shacl_error,
        }

    @staticmethod
    def _run_graph_intelligence(
        m2_reader: Any, project_id: int, *, graph_service: Any = None
    ) -> tuple[dict[str, Any] | None, list[dict], str | None]:
        """Opt-in graph intelligence: summary/centrality plus an orphan-element check.

        Runs the GRAPH-TOPOLOGY-001 RuleEvaluator
        (``app.engines.bimguard_graph_engine.GraphTopologyEngine``) over orphan
        elements found in the same graph build, and -- when ``graph_service``
        is injected (see ``BIMGuard_App.__init__``'s ``graph_service`` param,
        wired from ``app.bootstrap``'s Neo4j/Kùzu-backed ``GraphService``) --
        persists the same graph into it via ``ingest_ifc_to_graph``, so an
        analysis run with ``enable_graph=True`` populates the real graph
        database rather than only building an in-memory one. Persistence is
        best-effort: a Neo4j/Kùzu hiccup is logged and skipped, never costing
        the orphan-element findings below, which need only the in-memory graph.

        Builds the relationship graph once and reuses it for the summary, the
        persistence step, and the engine, rather than the independent graph
        builds ``_run_shacl_compliance`` and this used to each do. Wraps its
        own ``tracking(project_id, run_key="graph")`` context -- separate from
        the default pipeline's ``"default"`` run key -- so GRAPH-001 can
        report real progress via the existing pipeline tracker without
        resetting an in-flight analysis run for the same project (see
        CLAUDE.md's `PipelineTracker` per-run-key note).

        Returns ``(graph_summary, graph_engine_issues, graph_engine_error)``.
        Never raises: any failure is caught, logged, and reported as
        ``(None, [], None)`` -- exactly as ``graph_summary`` alone used to
        silently return ``None`` before this existed, so callers that only look
        at ``graph_summary`` see no behaviour change.
        """
        if not m2_reader or not getattr(m2_reader, "ifc_file", None):
            return None, [], None

        from app.services.pipeline_tracker import GRAPH_ENGINE, tracking
        from app.services.pipeline_tracker import complete as track_complete
        from app.services.pipeline_tracker import emit as track_emit
        from app.services.pipeline_tracker import fail as track_fail

        with tracking(project_id, run_key="graph"):
            try:
                from bimguard_core.engines.bimguard_graph_engine import GraphTopologyEngine
                from bimguard_core.ifc_reader.ifc_graph import (
                    build_ifc_graph,
                    build_ifc_graph_summary,
                    find_orphan_elements,
                    ingest_ifc_to_graph,
                )

                from app.modules.comparator.issue_adapter import lift_engine_result
                from app.modules.comparator.issue_schema import to_dict as issue_to_dict

                track_emit(GRAPH_ENGINE, "reading the model")
                graph = build_ifc_graph(m2_reader.ifc_file)
                summary = build_ifc_graph_summary(graph)

                if graph_service is not None:
                    try:
                        ingest_stats = ingest_ifc_to_graph(
                            m2_reader.ifc_file,
                            graph_service,
                            project_id=str(project_id),
                            bridge_classes=True,
                            graph=graph,
                        )
                        track_emit(
                            GRAPH_ENGINE,
                            None,
                            persisted_nodes=ingest_stats.get("nodes", 0),
                            persisted_edges=ingest_stats.get("edges", 0),
                        )
                    except Exception as ingest_exc:
                        logger.warning(
                            "Graph persistence skipped project_id=%d: %s",
                            project_id,
                            ingest_exc,
                        )

                orphans = find_orphan_elements(graph)
                track_emit(GRAPH_ENGINE, "checking connections", records=len(orphans))

                engine = GraphTopologyEngine()
                issues = []
                for record in orphans:
                    result = engine.evaluate(record)
                    issue = lift_engine_result(result, mechanism="GRAPH-TOPOLOGY-001")
                    if issue is not None:
                        issues.append(issue)

                track_complete(GRAPH_ENGINE, findings=len(issues))
                return summary, [issue_to_dict(issue) for issue in issues], None
            except Exception as exc:
                track_fail(GRAPH_ENGINE, str(exc))
                logger.debug("Optional graph intelligence generation skipped: %s", exc)
                return None, [], str(exc)

    @staticmethod
    def _run_arch_engine_compliance(
        *,
        enable_arch_engines: bool,
        ifc: dict,
        project_id: int,
        log_progress,
        egress_engine=None,
        spatial_engine=None,
        ruleset=None,
    ) -> tuple[list[dict], str | None]:
        """Opt-in engine_registry side-channel for the two existing ARCH engines.

        `EgressAnalysisEngine` (`ARCH-EGRESS-001`) and `SpatialDaylightEngine`
        (`ARCH-SPATIAL-001`) are registered in `engine_registry.py` and fully
        unit-tested (`tests/test_arch_engine_di.py`), but before this were
        never actually invoked from `orchestrate_workflow()` -- the live
        pipeline only ran the older, self-contained function checks
        (`ifc_egress.check_exit_count`/`check_egress_travel_distance`,
        `ifc_spatial.check_daylight_ratios`/`check_fire_separation`) that
        already resolve their own thresholds and populate
        `ifc["egress_checks"]`/`ifc["spatial_checks"]` for the UI.

        Those functions' per-record result dicts already carry exactly the
        keys these engines' `evaluate()` expects (space_guid, space_name,
        storey_name/storey, travel_distance_m, exit_count, floor_area_m2,
        total_window_area_m2, wall_guid, fire_rating_min, etc. -- see
        `tests/test_arch_engine_di.py`), so this re-evaluates each
        already-computed record through the registered engine instead of
        recomputing anything, purely to exercise the registry-based
        `RuleEvaluator` verdict path end to end. `enable_arch_engines`
        defaults to False everywhere, so `egress_checks`/`spatial_checks`
        and every other existing key are completely unaffected either way.

        `egress_engine`/`spatial_engine` are optional DI seams (tests inject
        their own instances); omitted, each engine uses `ruleset`.
        """
        if not enable_arch_engines:
            return [], None

        try:
            from bimguard_core.engines.bimguard_arch_engine import (
                EgressAnalysisEngine,
                SpatialDaylightEngine,
            )

            from app.modules.comparator.issue_adapter import lift_engine_result
            from app.modules.comparator.issue_schema import to_dict as issue_to_dict

            egress_engine = egress_engine or EgressAnalysisEngine(rules=ruleset)
            spatial_engine = spatial_engine or SpatialDaylightEngine(rules=ruleset)

            egress_checks = ifc.get("egress_checks") or {}
            spatial_checks = ifc.get("spatial_checks") or {}

            jobs: list[tuple[str, object, dict]] = []
            jobs += [
                ("ARCH-EGRESS-001", egress_engine, record)
                for record in (egress_checks.get("exit_count") or {}).get("results", [])
            ]
            jobs += [
                ("ARCH-EGRESS-001", egress_engine, record)
                for record in (egress_checks.get("travel_distance") or [])
            ]
            jobs += [
                ("ARCH-SPATIAL-001", spatial_engine, record)
                for record in (spatial_checks.get("daylight") or [])
            ]
            jobs += [
                ("ARCH-SPATIAL-001", spatial_engine, record)
                for record in (spatial_checks.get("fire_separation") or [])
            ]

            log_progress(66, "arch-engine-compliance-started", records=len(jobs))
            issues = []
            for mechanism, engine, record in jobs:
                result = engine.evaluate(record)
                issue = lift_engine_result(result, mechanism=mechanism)
                if issue is not None:
                    issues.append(issue)

            log_progress(67, "arch-engine-compliance-complete", findings=len(issues))
            return [issue_to_dict(issue) for issue in issues], None
        except Exception as exc:
            log_progress(67, "arch-engine-compliance-failed", error=type(exc).__name__)
            logger.exception("ARCH engine compliance checks failed project_id=%d", project_id)
            return [], str(exc)

    @staticmethod
    def _run_shacl_compliance(
        *,
        enable_shacl: bool,
        m2_reader,
        ifc_error,
        library_rules: list[dict],
        project_id: int,
        log_progress,
        egress_checks: dict | None = None,
        triplestore_service=None,
    ) -> tuple[list[dict], str | None]:
        """Opt-in SHACL side-channel: never touches rule_compliance/audit_issues.

        This is deliberately independent of the rule_compliance path above --
        `enable_shacl` defaults to False everywhere, so orchestrate_workflow's
        existing behaviour is completely unchanged unless a caller explicitly
        opts in. When enabled, it builds a BOT graph
        (`bimguard_core.ifc_reader.bot_graph`) from the already-loaded IFC model,
        enriches it with already-computed engine outputs
        (`bimguard_core.ifc_reader.bot_graph_enrichment`), compiles whichever
        `library_rules` are SHACL-eligible
        (`bimguard_core._helpers.shacl_generator`), and returns findings as
        plain dicts via `issue_adapter.lift_shacl_report()` -- a separate
        `shacl_issues` key on the result, not merged into `audit_issues`,
        so it cannot regress the existing merge path.
        """
        if not enable_shacl or not m2_reader or ifc_error or not library_rules:
            return [], None

        try:
            from bimguard_core._helpers.shacl_generator import compile_shapes
            from bimguard_core.engines.bimguard_shacl_engine import ShaclComplianceEngine
            from bimguard_core.ifc_reader.bot_graph import build_bot_graph
            from bimguard_core.ifc_reader.bot_graph_enrichment import (
                enrich_bot_graph_with_engine_outputs,
            )
            from bimguard_core.ifc_reader.ifc_graph import build_ifc_graph
            from bimguard_core.ifc_reader.ifc_spatial import IFCSpatialAdjacency

            from app.modules.comparator.engine_registry import RuleEvaluationContext
            from app.modules.comparator.issue_adapter import lift_shacl_report
            from app.modules.comparator.issue_schema import to_dict as issue_to_dict

            log_progress(91, "shacl-compliance-started", rules=len(library_rules))
            shapes = compile_shapes(library_rules)
            if len(shapes) == 0:
                log_progress(91, "shacl-compliance-skipped", reason="no-eligible-rules")
                return [], None

            adjacency = IFCSpatialAdjacency(m2_reader.ifc_file).build()
            bot_graph = build_bot_graph(build_ifc_graph(m2_reader.ifc_file), adjacency)
            enrich_bot_graph_with_engine_outputs(
                bot_graph, m2_reader=m2_reader, egress_checks=egress_checks
            )

            result = ShaclComplianceEngine().evaluate(
                bot_graph,
                context=RuleEvaluationContext(
                    rule_type="CODE-SHACL", element=bot_graph, metadata={"shapes_graph": shapes}
                ),
            )

            if triplestore_service:
                # Persist the domain graph plus its RASE/AEC3PO regulatory
                # provenance (app.modules.rule_builder.aec3po_exporter) so
                # both are queryable via /api/sparql -- but never the SHACL
                # shapes graph itself, which is validation-engine plumbing
                # (sh:NodeShape, sh:sparql, ...), not domain or regulatory
                # data, and would otherwise pollute every SPARQL query
                # against the project's graph.
                from app.modules.rule_builder.aec3po_exporter import export_aec3po

                persisted_graph = bot_graph + export_aec3po(library_rules)
                triplestore_service.load_graph(project_id, persisted_graph)

            issues = (
                lift_shacl_report(result.raw_result, shapes_graph=shapes)
                if result.raw_result is not None
                else []
            )
            log_progress(92, "shacl-compliance-complete", findings=len(issues))
            return [issue_to_dict(issue) for issue in issues], None
        except Exception as exc:
            log_progress(92, "shacl-compliance-failed", error=type(exc).__name__)
            logger.exception("SHACL compliance checks failed project_id=%d", project_id)
            return [], str(exc)

    @staticmethod
    def _merge_audit_results(
        analysis_service,
        theme_result: dict,
        rule_compliance: list[dict],
        project_id: int,
        log_progress,
    ) -> None:
        """Fold the rule findings into the shared audit issue lists.

        Mutates ``theme_result["audit_issues"]``/``["data_quality_issues"]`` in place.
        """
        log_progress(95, "audit-results-merging", results=len(rule_compliance))
        existing_issue_count = len(theme_result["audit_issues"])
        audit_result = analysis_service.include_rule_results(
            {
                "pipeline": "audit",
                "element_count": len(theme_result["compliance_results"]),
                "results": theme_result["compliance_results"],
                "issues": theme_result["audit_issues"],
                "data_quality_issues": theme_result["data_quality_issues"],
            },
            rule_compliance,
            run_id=f"BGR-{project_id}",
        )
        theme_result["audit_issues"] = audit_result["issues"]
        theme_result["data_quality_issues"] = audit_result["data_quality_issues"]
        logger.info(
            "Audit merge complete project_id=%d rule_failures_added=%d total_issues=%d data_quality_issues=%d",
            project_id,
            len(theme_result["audit_issues"]) - existing_issue_count,
            len(theme_result["audit_issues"]),
            len(theme_result["data_quality_issues"]),
        )
