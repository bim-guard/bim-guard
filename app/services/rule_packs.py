"""Rule packs: the rules, limits and words the engine works with.

Packs are data and live outside this repository. ``BIM_GUARD_RULE_PACKS`` names
the folder that holds them, one ``<pack>/pack.json`` each. ``bimguard_core``
describes the format. Without packs the app still starts: it uses the rules in
its database, and the checks that need a limit say that no rule was found.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from bimguard_core import CompiledRuleset, RulesetError, compile_ruleset

from app.logging_config import get_logger

logger = get_logger(__name__)

PACKS_ENV = "BIM_GUARD_RULE_PACKS"


def load_packs() -> dict[str, dict[str, Any]]:
    """Every readable pack, by folder name. An unreadable one is reported and left out."""
    folder = os.environ.get(PACKS_ENV, "").strip()
    packs: dict[str, dict[str, Any]] = {}
    for path in sorted(Path(folder).glob("*/pack.json")) if folder else []:
        try:
            pack = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(pack, dict):
                raise ValueError("a pack must be a JSON object")
        except (OSError, ValueError):
            logger.exception("Rule pack %s could not be read", path.parent.name)
            continue
        packs[path.parent.name] = pack
    if not packs:
        logger.warning("No rule packs found (%s=%r). Using only the rules in the database.", PACKS_ENV, folder)
    return packs


def active_ruleset(rules_service: Any, ruleset_ids: Iterable[str] = ()) -> CompiledRuleset:
    """The ruleset for one analysis, with the values users have edited in the database.

    ``ruleset_ids`` are the rulesets the user chose; none means all of them. Packs
    without a ruleset id hold words that apply to every code, so they always count.
    """
    chosen = set(ruleset_ids)
    packs = [
        pack
        for pack in load_packs().values()
        if not pack.get("ruleset_id") or not chosen or pack["ruleset_id"] in chosen
    ]
    stored = {
        pack["ruleset_id"]: rules_service.list_by_ruleset(pack["ruleset_id"])
        for pack in packs
        if pack.get("ruleset_id")
    }
    try:
        return compile_ruleset(packs, rules=stored)
    except RulesetError:
        logger.exception("The rule packs cannot be used together. Checks that need a limit are not evaluated.")
        return CompiledRuleset(jurisdiction="", ruleset_id="")
