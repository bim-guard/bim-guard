"""Tests for CompiledRuleset compilation and core engine integration (W1)."""

from __future__ import annotations

from bimguard_core.engines.bimguard_arch_engine import EgressAnalysisEngine, SpatialDaylightEngine

from app.services.ruleset_compiler import compile_ruleset_from_rows


def test_compile_ruleset_extracts_semantic_thresholds_and_evaluates_engines() -> None:
    """compile_ruleset_from_rows maps DB rule rows into a digest-stamped CompiledRuleset."""
    rows = [
        {
            "rule_id": "OBC-9.9.10.1",
            "reference": "OBC 9.9.10.1",
            "property_name": "TravelDistance",
            "target_ifc_class": "IfcSpace",
            "operator": "<=",
            "check_value": 25.0,
            "unit": "m",
        },
        {
            "rule_id": "OBC-9.9.4.1",
            "reference": "OBC 9.9.4.1",
            "property_name": "ExteriorExitCount",
            "target_ifc_class": "IfcBuildingStorey",
            "operator": ">=",
            "check_value": 2,
            "unit": "count",
        },
        {
            "rule_id": "OBC-9.7.2.3",
            "reference": "OBC 9.7.2.3",
            "property_name": "DaylightRatio",
            "target_ifc_class": "IfcSpace",
            "operator": ">=",
            "check_value": 0.05,
            "unit": "ratio",
        },
    ]
    compiled = compile_ruleset_from_rows(rows, ruleset_id="BUILDING-CODE-PART9")
    assert len(compiled.digest) == 64
    assert compiled.get_threshold("egress.max_travel_distance").value == 25.0
    assert compiled.get_threshold("egress.min_exits_per_floor").value == 2.0
    assert compiled.get_threshold("spatial.min_daylight_ratio").value == 0.05

    egress = EgressAnalysisEngine()
    assert egress.evaluate({"space_guid": "S1", "travel_distance_m": 20.0}, rules=compiled).status == "PASS"
    assert egress.evaluate({"space_guid": "S2", "travel_distance_m": 30.0}, rules=compiled).status == "FAIL"

    spatial = SpatialDaylightEngine()
    assert spatial.evaluate({"space_guid": "S1", "daylight_ratio": 0.1}, rules=compiled).status == "PASS"
