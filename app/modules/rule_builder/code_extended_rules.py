"""Load extended building-code rules from injected static assets."""

from __future__ import annotations

from app.modules.contracts import StaticAssetReader


def load_extended_rules(asset_reader: StaticAssetReader | None = None) -> list[dict]:
    """Read extended code rules from ``asset_reader``."""
    if asset_reader is None:
        return []
    payload = asset_reader.get_asset_json("ruleset:BUILDING-CODE-PART9-EXT")
    if payload is None:
        return []
    if not isinstance(payload, dict):
        raise ValueError("Missing static asset ruleset:BUILDING-CODE-PART9-EXT")
    rules = payload.get("rules")
    if not isinstance(rules, list):
        raise ValueError("Invalid extended ruleset: expected a 'rules' array")
    return rules
