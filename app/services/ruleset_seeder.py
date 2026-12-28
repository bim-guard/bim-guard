"""Put the starting rules into the rule library.

Rule packs are data and live outside this repository. ``BIM_GUARD_RULE_PACKS``
names the folder that holds them, one ``<pack>/pack.json`` each. Without it the
app starts with the rules already in its database.

Seeding only adds rules that are missing. It never changes or deletes one.
"""

import json
import os
from pathlib import Path

from app.logging_config import get_logger
from app.services.rules_service import RuleService

logger = get_logger(__name__)

PACKS_ENV = "BIM_GUARD_RULE_PACKS"

# ── Helpers ───────────────────────────────────────────────────────────────────


def _pack_files() -> list[Path]:
    """The configured rule packs, in name order. Empty when there are none."""
    folder = os.environ.get(PACKS_ENV, "").strip()
    packs = sorted(Path(folder).glob("*/pack.json")) if folder else []
    if not packs:
        logger.warning("No rule packs found (%s=%r). Using only the rules in the database.", PACKS_ENV, folder)
    return packs


def _create(svc: RuleService, **kwargs) -> None:
    """Thin wrapper that sets extraction_method='seed' by default."""
    kwargs.setdefault("extraction_method", "seed")
    kwargs.setdefault("severity", "mandatory")
    svc.create_rule(**kwargs)


# Part 9's seed content has, at different times, cited the same clause
# under two conventions -- "OBC 9.6.4" and "CODE 9.6.4" -- same clause
# number, different prefix. Comparing raw `reference` strings missed that
# these are the same rule, letting the rename accumulate a duplicate row
# every time the other convention's seed source ran (audit: 18 rows across
# 12 clauses found 2026-09-18, see
# supabase/migrations/20260918155453_dedupe_part9_rules_by_content.sql and
# its 2026-09-18 follow-up). Normalizing the prefix away here closes that
# gap at its source instead of relying on a one-time cleanup migration.
_LEGACY_REFERENCE_PREFIXES = ("OBC ", "CODE ")


def _normalize_reference(reference: str) -> str:
    """Strip a known reference-prefix rename so the same clause dedupes as one rule."""
    stripped = reference.strip()
    upper = stripped.upper()
    for prefix in _LEGACY_REFERENCE_PREFIXES:
        if upper.startswith(prefix):
            return stripped[len(prefix) :].strip()
    return stripped


def _seed_pack(svc: RuleService, path: Path) -> tuple[str, int]:
    """Add the rules of one pack that are not stored yet. Returns its ruleset id and how many."""
    ruleset = json.loads(path.read_text(encoding="utf-8"))
    stored = {
        (_normalize_reference(row["reference"]), row["target_ifc_class"], row["property_name"])
        for row in svc.rows_for_ruleset(ruleset["ruleset_id"])
    }
    missing = {}
    for rule in ruleset["rules"]:
        reference = rule.get("ref") or rule["reference"]
        target = rule.get("target") or rule["target_ifc_class"]
        key = (_normalize_reference(reference), target, rule["property_name"])
        if key in missing:
            # Two rules that differ only in scope. Scope cannot be told apart yet (spec 02).
            logger.warning("Rule pack %s: skipped a second %s rule for %s", path.parent.name, key[2], target)
        else:
            missing[key] = rule
    missing = [rule for key, rule in missing.items() if key not in stored]
    added = svc.import_ruleset(ruleset | {"rules": missing}) if missing else 0
    return ruleset["ruleset_id"], added


def seed_architectural_code_rules(svc: RuleService) -> int:
    """Ensure hardcoded architectural egress, exit, daylight, and fire separation rules exist in DB."""
    count = 0
    rules_to_seed = [
        {
            "reference": "CODE 9.9.10.1",
            "rule_type": "egress_path",
            "rule_category": "circulation",
            "description": "Maximum egress travel distance from habitable room to exit — 25.0 m",
            "target_ifc_class": "IfcSpace",
            "property_name": "TravelDistance",
            "operator": "<=",
            "check_value": 25.0,
            "unit": "m",
            "ruleset_id": "BUILDING-CODE-PART9",
            "mechanism": "CODE",
            "category": "Arch",
            "severity": "mandatory",
        },
        {
            "reference": "CODE 9.9.4.1",
            "rule_type": "numeric_comparison",
            "rule_category": "circulation",
            "description": "Minimum number of exterior exits per building storey — 1",
            "target_ifc_class": "IfcBuildingStorey",
            "property_name": "ExitCount",
            "operator": ">=",
            "check_value": 1.0,
            "unit": "count",
            "ruleset_id": "BUILDING-CODE-PART9",
            "mechanism": "CODE",
            "category": "Arch",
            "severity": "mandatory",
        },
        {
            "reference": "CODE 9.7.2.3",
            "rule_type": "spatial_adjacency",
            "rule_category": "daylight",
            "description": "Minimum window glazing area to floor area ratio for habitable spaces — 1/10 (0.10)",
            "target_ifc_class": "IfcSpace",
            "property_name": "DaylightRatio",
            "operator": ">=",
            "check_value": 0.10,
            "unit": "ratio",
            "ruleset_id": "BUILDING-CODE-PART9",
            "mechanism": "CODE",
            "category": "Arch",
            "severity": "mandatory",
        },
        {
            "reference": "CODE 9.10.9.14.PW",
            "rule_type": "spatial_adjacency",
            "rule_category": "fire_safety",
            "description": "Fire-rated wall between dwelling units (party wall) — minimum 45-minute fire resistance",
            "target_ifc_class": "IfcWall",
            "property_name": "FireRating",
            "operator": ">=",
            "check_value": 45.0,
            "unit": "min",
            "ruleset_id": "BUILDING-CODE-PART9",
            "mechanism": "CODE",
            "category": "Arch",
            "severity": "mandatory",
        },
    ]

    # Window data-completeness checks: presence-only, not code-mandated
    # thresholds. Life-safety window properties (fire/acoustic/security
    # rating, thermal transmittance, egress/fire-exit flags, ...) live in
    # Pset_WindowCommon but are almost never populated by default in
    # authoring tools — ComplianceComparator already treats a missing
    # property as MISSING_DATA (or PARTIAL if some elements have it), never
    # PASS, so these rules surface "this window has no documented X" rather
    # than asserting compliance against a threshold nobody has verified.
    # Kept in a separate ruleset_id / mechanism from the seeded "CODE"
    # building-code rows above so they're never mistaken for real regulatory citations.
    window_pset_common_fields = [
        "FireRating",
        "AcousticRating",
        "SecurityRating",
        "ThermalTransmittance",
        "Infiltration",
        "IsExternal",
        "HandicapAccessible",
        "FireExit",
        "SelfClosing",
        "SmokeStop",
    ]
    for field_name in window_pset_common_fields:
        rules_to_seed.append({
            "reference": f"BIMGUARD-WIN.{field_name}",
            "rule_type": "property_presence",
            "rule_category": "window_documentation",
            "description": (
                f"Pset_WindowCommon.{field_name} should be documented on every "
                f"window (BIM-Guard data-completeness check — flags undocumented "
                f"data as MISSING_DATA, not a jurisdiction-specific threshold)"
            ),
            "target_ifc_class": "IfcWindow",
            "property_name": field_name,
            "operator": "documented",
            "ruleset_id": "BIMGUARD-WINDOW-DATA",
            "mechanism": "DATA_QC",
            "category": "Arch",
            "severity": "recommended",
        })

    # Normalized the same way as _rule_key: these hardcoded "CODE ..."
    # references duplicate clauses the JSON-imported rulesets above already
    # seeded under an "OBC ..." prefix, and a raw-reference guard missed that.
    existing_refs = {_normalize_reference(ref) for ref in (row["reference"] for row in svc._rules.rows)}

    for item in rules_to_seed:
        if _normalize_reference(item["reference"]) not in existing_refs:
            _create(svc, **item)
            count += 1

    return count


def seed_rule_packs(svc: RuleService) -> dict[str, int]:
    """Seed every configured rule pack. A faulty pack is reported and does not stop the others."""
    seeded: dict[str, int] = {}
    for path in _pack_files():
        try:
            ruleset_id, added = _seed_pack(svc, path)
        except (OSError, ValueError, KeyError, TypeError):
            logger.exception("Rule pack %s could not be loaded", path.parent.name)
            continue
        seeded[ruleset_id] = added
        logger.info("Rule pack %s: %d rules added to %s", path.parent.name, added, ruleset_id)
    return seeded


# ── Public entry point ────────────────────────────────────────────────────────


def seed_engine_rulesets(svc: RuleService) -> dict[str, int]:
    """Seed every engine ruleset the application ships with.

    Covers the architectural code rules.

    Idempotent: skips any ruleset already present in the DB.
    Returns a dict of {ruleset_id: rows_inserted}.
    """
    seeders = (("BUILDING-CODE-PART9-ARCH", seed_architectural_code_rules),)

    # Isolated per ruleset. A shared try/except let one unreachable static
    # asset abort every seeder after it.
    seeded: dict[str, int] = {}
    for ruleset_id, seeder in seeders:
        try:
            seeded[ruleset_id] = seeder(svc)
        except Exception as exc:
            print(f"[RulesetSeeder] Warning: {ruleset_id} not seeded: {exc}")
    return seeded
