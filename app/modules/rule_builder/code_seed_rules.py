"""Load and seed baseline building-code rules from injected static assets."""

from __future__ import annotations

from app.modules.config import SOURCE_DOC_SEED
from app.modules.contracts import StaticAssetReader
from app.modules.rule_builder.rule_generator import RuleGenerator
from app.modules.rule_builder.rule_store import RuleStore


def load_seed_rules(asset_reader: StaticAssetReader | None = None) -> list[dict]:
    """Read baseline code rules from ``asset_reader``."""
    if asset_reader is None:
        return []
    payload = asset_reader.get_asset_json("ruleset:BUILDING-CODE-PART9")
    if payload is None:
        return []
    if not isinstance(payload, dict):
        raise ValueError("Missing static asset ruleset:BUILDING-CODE-PART9")
    rules = payload.get("rules")
    if not isinstance(rules, list):
        raise ValueError("Invalid baseline ruleset: expected a 'rules' array")
    return rules


def seed_rules(
    store: RuleStore,
    generator: RuleGenerator,
    *,
    asset_reader: StaticAssetReader | None = None,
    rules: list[dict] | None = None,
) -> int:
    """Seed baseline code rules when the target store is empty."""
    existing_count = store.count()

    if existing_count > 0:
        print(f"[SeedRules] DB already has {existing_count} rules - skipping seed")
        print("  To re-seed, call store.clear_all_rules() first")
        return 0

    seed_payload = rules if rules is not None else load_seed_rules(asset_reader)
    print(f"[SeedRules] Seeding {len(seed_payload)} baseline code rules...\n")
    saved_ids = generator.save_batch(seed_payload, source_doc=SOURCE_DOC_SEED)
    print(f"\n[SeedRules] Done - {len(saved_ids)} rules saved to DB")
    return len(saved_ids)
