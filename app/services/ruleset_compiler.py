"""Compile live DB rules or persisted rule_snapshots into immutable CompiledRuleset objects."""

from __future__ import annotations

from typing import Any, Iterable

from bimguard_core.contracts import CompiledRuleset, RuleRecord, Threshold


def compile_ruleset_from_rows(
    rows: Iterable[dict[str, Any]],
    *,
    ruleset_id: str,
    jurisdiction: str = "OBC-2023",
) -> CompiledRuleset:
    """Compile raw rule dicts (from RuleService or rule_snapshots) into a CompiledRuleset."""
    thresholds: dict[str, Threshold] = {}
    records: list[RuleRecord] = []

    egress_window_map = {
        "EgressWindowClearArea": ("egress.window.clear_area_m2", "m2"),
        "EgressWindowClearWidth": ("egress.window.clear_width_mm", "mm"),
        "EgressWindowClearHeight": ("egress.window.clear_height_mm", "mm"),
        "EgressWindowMaxSillHeight": ("egress.window.max_sill_height_mm", "mm"),
    }

    for row in rows:
        rule_id = str(row.get("rule_id") or row.get("reference") or "")
        ref = str(row.get("reference") or "")
        prop = str(row.get("property_name") or "")
        ifc_class = str(row.get("target_ifc_class") or "")
        unit = str(row.get("unit") or "")
        check_val = row.get("check_value")

        records.append(
            RuleRecord(
                rule_id=rule_id,
                mechanism=str(row.get("mechanism") or "CODE"),
                target_ifc_class=ifc_class,
                property_name=prop,
                operator=str(row.get("operator") or ">="),
                check_value=check_val,
                unit=unit,
                reference=ref,
            )
        )

        if check_val is None or str(check_val).strip() == "":
            continue
        try:
            num_val = float(check_val)
        except (TypeError, ValueError):
            continue

        if "9.9.10.1" in ref and "egress.max_travel_distance" not in thresholds:
            thresholds["egress.max_travel_distance"] = Threshold(
                key="egress.max_travel_distance",
                value=num_val,
                unit=unit or "m",
                reference=ref,
                rule_id=rule_id,
            )
        elif "9.9.4.1" in ref and "egress.min_exits_per_floor" not in thresholds:
            thresholds["egress.min_exits_per_floor"] = Threshold(
                key="egress.min_exits_per_floor",
                value=num_val,
                unit=unit or "count",
                reference=ref,
                rule_id=rule_id,
            )
        elif prop in egress_window_map:
            sem_key, default_unit = egress_window_map[prop]
            if sem_key not in thresholds:
                thresholds[sem_key] = Threshold(
                    key=sem_key,
                    value=num_val,
                    unit=unit or default_unit,
                    reference=ref,
                    rule_id=rule_id,
                )
        elif (
            "9.7.2.3" in ref or prop == "DaylightRatio" or (unit.lower() == "ratio" and "9.7.2" in ref)
        ) and 0.0 < num_val <= 1.0 and "spatial.min_daylight_ratio" not in thresholds:
            thresholds["spatial.min_daylight_ratio"] = Threshold(
                key="spatial.min_daylight_ratio",
                value=num_val,
                unit=unit or "ratio",
                reference=ref,
                rule_id=rule_id,
            )
        elif (
            "9.10.9" in ref
            and ifc_class == "IfcWall"
            and num_val > 1.0
            and "spatial.min_fire_rating" not in thresholds
        ):
            thresholds["spatial.min_fire_rating"] = Threshold(
                key="spatial.min_fire_rating",
                value=num_val,
                unit=unit or "min",
                reference=ref,
                rule_id=rule_id,
            )

    return CompiledRuleset(
        jurisdiction=jurisdiction,
        ruleset_id=ruleset_id,
        thresholds=thresholds,
        rules=tuple(records),
    )


def compile_ruleset(
    rules_service: Any,
    ruleset_id: str,
    *,
    jurisdiction: str = "OBC-2023",
) -> CompiledRuleset:
    """Compile a ruleset directly from RuleService."""
    rows = rules_service.list_by_ruleset(ruleset_id)
    return compile_ruleset_from_rows(rows, ruleset_id=ruleset_id, jurisdiction=jurisdiction)
