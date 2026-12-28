"""Limits and room words for tests. The app gets its own from the rule packs."""

from __future__ import annotations

from bimguard_core import compile_ruleset
from bimguard_core.contracts import CompiledRuleset

ENGLISH = {
    "rooms": {
        "types": {
            "bedroom": ["bedroom", "bed room", "guest room"],
            "living": ["living", "living room", "lounge", "family room", "great room", "recreation room", "den"],
            "kitchen": ["kitchen", "kitchenette"],
            "dining": ["dining", "dining room"],
            "bathroom": ["bathroom", "bath", "ensuite", "en suite"],
            "toilet": ["toilet", "wc", "w c", "water closet", "washroom", "restroom"],
            "laundry": ["laundry"],
            "utility": ["utility"],
            "storage": ["storage", "store", "store room"],
            "closet": ["closet", "walk in closet"],
            "corridor": ["corridor", "hallway", "hall", "passage"],
            "lobby": ["lobby", "foyer", "entry", "vestibule"],
            "stair": ["stair", "staircase"],
            "office": ["office", "study"],
            "garage": ["garage"],
            "balcony": ["balcony", "terrace"],
            "mechanical": ["mechanical", "electrical", "shaft"],
        },
        "groups": {"sleeping": {"words": ["bedroom", "guest room"]}},
    },
    "window_openings": {
        "SIDEHUNGLEFTHAND": [0.90, 0.90],
        "SLIDINGHORIZONTAL": [0.48, 0.90],
        "SLIDINGVERTICAL": [0.90, 0.46],
        "FIXEDCASEMENT": [0.0, 0.0],
    },
}

WORDS = compile_ruleset([ENGLISH])


def limits(**values: float) -> CompiledRuleset:
    """A ruleset with these limits, e.g. ``limits(egress__min_exits_per_floor=1)``."""
    return compile_ruleset([{"limits": {key.replace("__", "."): {"value": v, "unit": _unit(key)} for key, v in values.items()}}])


def _unit(key: str) -> str:
    from bimguard_core import LIMITS

    return LIMITS[key.replace("__", ".")]
