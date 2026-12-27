"""Canonical JSON and IDS XML import/export helpers for compliance rulesets."""

from __future__ import annotations

import json
from typing import Any


def parse_ruleset_import_rows(json_data: dict, check_categories: Any) -> list[dict]:
    """Parse a canonical JSON ruleset document into kwargs dicts for ``create_rules_bulk``."""
    ruleset_id = str(json_data.get("ruleset_id") or "").strip()
    if not ruleset_id:
        raise ValueError("JSON ruleset must have a non-empty 'ruleset_id'.")

    rules = json_data.get("rules")
    if not isinstance(rules, list):
        raise ValueError("JSON ruleset must have a 'rules' array.")

    top_mechanism = str(json_data.get("mechanism") or "")
    top_category = str(json_data.get("category") or "")
    to_create: list[dict] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        desc = str(rule.get("desc") or rule.get("description") or "").strip()
        if not desc:
            continue
        to_create.append(
            dict(
                reference=str(rule.get("ref") or rule.get("reference") or "").strip(),
                rule_type=str(rule.get("rule_type") or "numeric_comparison"),
                description=desc,
                target_ifc_class=str(
                    rule.get("target") or rule.get("target_ifc_class") or "Unspecified"
                ).strip(),
                source_text=str(rule.get("source_text") or ""),
                property_set=str(rule.get("property_set") or ""),
                property_name=str(rule.get("property_name") or ""),
                fallback_property=str(rule.get("fallback_property") or ""),
                operator=str(rule.get("operator") or ""),
                check_value=(
                    rule.get("check_value") if "check_value" in rule else rule.get("value")
                ),
                value_min=rule.get("value_min"),
                value_max=rule.get("value_max"),
                unit=str(rule.get("unit") or ""),
                applies_when=rule.get("applies_when") or {},
                severity=str(rule.get("severity") or "mandatory"),
                keyword=str(rule.get("keyword") or ""),
                compliance_type=str(rule.get("compliance_type") or ""),
                exceptions=rule.get("exceptions") or [],
                related_refs=rule.get("related_refs") or [],
                overridden_by=str(rule.get("overridden_by") or ""),
                confidence=(
                    float(rule["confidence"]) if rule.get("confidence") is not None else None
                ),
                extraction_method=str(rule.get("extraction_method") or "import"),
                needs_review=bool(rule.get("needs_review", False)),
                mechanism=str(rule.get("mechanism") or top_mechanism),
                ruleset_id=ruleset_id,
                rule_category=str(rule.get("rule_category") or "property_check"),
                category=str(rule.get("category") or top_category),
                check_category_id=check_categories.id_for_name(
                    rule.get("check_category"),
                    str(rule.get("target") or rule.get("target_ifc_class") or ""),
                ),
                parameters=json.dumps(rule.get("parameters") or {}),
            )
        )
    return to_create


def _json_scalar(value: Any) -> Any:
    """Decode a JSON-encoded scalar column (check_value/value_min/value_max)."""
    if value in (None, ""):
        return None
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value


def _json_container(value: Any) -> Any:
    """Decode a JSON-encoded object/array column, dropping it if empty."""
    if isinstance(value, (dict, list)):
        return value or None
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed or None


def export_ruleset(ruleset_id: str, rules: list[dict]) -> dict:
    """Export rules as a canonical JSON ruleset document."""
    out_rules = []
    for r in rules:
        entry: dict[str, Any] = {
            "ref": r.get("reference") or r.get("rule_id") or "",
            "rule_type": r.get("rule_type") or "numeric_comparison",
            "rule_category": r.get("rule_category") or "",
            "desc": r.get("description") or "",
            "target": r.get("target_ifc_class") or "",
            "source_text": r.get("source_text") or "",
            "property_set": r.get("property_set") or "",
            "property_name": r.get("property_name") or "",
            "fallback_property": r.get("fallback_property") or "",
            "operator": r.get("operator") or "",
            "check_value": _json_scalar(r.get("check_value")),
            "value_min": _json_scalar(r.get("value_min")),
            "value_max": _json_scalar(r.get("value_max")),
            "unit": r.get("unit") or "",
            "severity": r.get("severity") or "mandatory",
            "keyword": r.get("keyword") or "",
            "compliance_type": r.get("compliance_type") or "",
            "overridden_by": r.get("overridden_by") or "",
            "extraction_method": r.get("extraction_method") or "",
            "needs_review": bool(r.get("needs_review", False)),
            "mechanism": r.get("mechanism") or "",
            "category": r.get("category") or "",
        }
        applies_when = _json_container(r.get("applies_when"))
        if applies_when:
            entry["applies_when"] = applies_when
        exceptions = _json_container(r.get("exceptions"))
        if exceptions:
            entry["exceptions"] = exceptions
        related_refs = _json_container(r.get("related_refs"))
        if related_refs:
            entry["related_refs"] = related_refs
        if r.get("confidence") not in (None, ""):
            entry["confidence"] = r.get("confidence")
        entry = {
            k: v
            for k, v in entry.items()
            if not (v is None or v == "") and not (v is False and k != "needs_review")
        }
        out_rules.append(entry)

    return {"ruleset_id": ruleset_id, "rules": out_rules}


def export_ids_xml(ruleset_id: str, rules: list[dict]) -> str:
    """Export rules as an IDS XML payload."""
    from app.modules.rule_builder.ids_exporter import export_ids_for_ruleset

    return export_ids_for_ruleset(ruleset_id, rules)


def import_ids_xml(xml_text: str, ruleset_id: str | None = None) -> list[dict]:
    """Import rules from an IDS XML payload."""
    from app.modules.rule_builder.ids_exporter import import_ids_ruleset

    return import_ids_ruleset(xml_text, ruleset_id)
