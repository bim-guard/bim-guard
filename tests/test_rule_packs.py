"""Rule packs are loaded from a folder outside the repository."""

import json

import pytest

from app.services import ruleset_seeder
from app.services.rules_service import RuleService
from tests.fakes import MemoryTable


def _rule(reference, name="FireRating", **extra):
    return {
        "reference": reference,
        "description": f"Check {name}",
        "target_ifc_class": "IfcWall",
        "property_name": name,
        "operator": "documented",
        **extra,
    }


@pytest.fixture
def packs(tmp_path, monkeypatch):
    """A function that writes a pack into the configured folder."""
    monkeypatch.setenv(ruleset_seeder.PACKS_ENV, str(tmp_path))

    def write(name, content):
        (tmp_path / name).mkdir()
        text = content if isinstance(content, str) else json.dumps(content)
        (tmp_path / name / "pack.json").write_text(text, encoding="utf-8")

    return write


@pytest.fixture
def library():
    return RuleService(rules_repo=MemoryTable(), folders_repo=MemoryTable())


def test_a_pack_is_added_once(packs, library):
    packs("sample", {"ruleset_id": "SAMPLE", "mechanism": "CODE", "rules": [_rule("S.1"), _rule("S.2")]})

    assert ruleset_seeder.seed_rule_packs(library) == {"SAMPLE": 2}
    assert ruleset_seeder.seed_rule_packs(library) == {"SAMPLE": 0}
    assert {row["reference"] for row in library.list_rules()} == {"S.1", "S.2"}


def test_short_field_names_and_old_prefixes_are_understood(packs, library):
    old_style = {"ref": "9.1", "desc": "Width", "target": "IfcDoor", "property_name": "Width", "operator": ">=", "check_value": 800}
    packs("a", {"ruleset_id": "SAMPLE", "rules": [old_style]})
    packs("b", {"ruleset_id": "SAMPLE", "rules": [old_style | {"ref": "CODE 9.1"}]})

    ruleset_seeder.seed_rule_packs(library)

    assert len(library.list_rules()) == 1


def test_a_faulty_pack_does_not_stop_the_others(packs, library):
    packs("a-broken", "{not json")
    packs("b-incomplete", {"rules": []})
    packs("c-good", {"ruleset_id": "GOOD", "rules": [_rule("G.1")]})

    assert ruleset_seeder.seed_rule_packs(library) == {"GOOD": 1}


def test_rules_that_differ_only_in_scope_load_the_first(packs, library):
    inside, outside = (_rule("Q", applies_when={"location": place}) for place in ("interior", "exterior"))
    packs("sample", {"ruleset_id": "SAMPLE", "rules": [inside, outside]})

    assert ruleset_seeder.seed_rule_packs(library) == {"SAMPLE": 1}
    assert "interior" in str(library.list_rules()[0]["applies_when"])


@pytest.mark.parametrize("folder", ["", "/no/such/folder"])
def test_the_app_starts_without_packs(folder, library, monkeypatch):
    monkeypatch.setenv(ruleset_seeder.PACKS_ENV, folder)

    assert ruleset_seeder.seed_rule_packs(library) == {}
