"""Copy the rules of the configured packs into the rule library.

Seeding only adds rules that are missing. It never changes or deletes one.
"""

from typing import Any

from app.logging_config import get_logger
from app.services.rule_packs import load_packs
from app.services.rules_service import RuleService

logger = get_logger(__name__)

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


def _seed_pack(svc: RuleService, name: str, ruleset: dict[str, Any]) -> int:
    """Add the rules of one pack that are not stored yet, and return how many."""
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
            logger.warning("Rule pack %s: skipped a second %s rule for %s", name, key[2], target)
        else:
            missing[key] = rule
    missing = [rule for key, rule in missing.items() if key not in stored]
    return svc.import_ruleset(ruleset | {"rules": missing}) if missing else 0


def seed_rule_packs(svc: RuleService) -> dict[str, int]:
    """Seed every configured rule pack. A faulty pack is reported and does not stop the others."""
    seeded: dict[str, int] = {}
    for name, pack in load_packs().items():
        if not pack.get("rules"):
            continue  # words and factors only
        try:
            ruleset_id, added = pack["ruleset_id"], _seed_pack(svc, name, pack)
        except (ValueError, KeyError, TypeError):
            logger.exception("Rule pack %s could not be loaded", name)
            continue
        seeded[ruleset_id] = added
        logger.info("Rule pack %s: %d rules added to %s", name, added, ruleset_id)
    return seeded
