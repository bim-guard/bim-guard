"""Tests for SemanticBSDDMapper against the local bSDD ontology reference."""

from __future__ import annotations

from app.ai.bsdd_mapper import SemanticBSDDMapper


def test_bsdd_mapper_resolves_fire_rating_and_thermal_transmittance():
    mapper = SemanticBSDDMapper()

    fire_matches = mapper.map_property("Fire Rating", ifc_class="IfcDoor")
    assert fire_matches
    assert fire_matches[0].name.lower().replace(" ", "") == "firerating"
    assert fire_matches[0].score >= 0.9

    uval_matches = mapper.map_property("thermal_transmittance", ifc_class="IfcWall")
    assert uval_matches
    assert "thermaltransmittance" in uval_matches[0].name.lower().replace(" ", "")
    assert uval_matches[0].score >= 0.8


def test_bsdd_mapper_handles_empty_query():
    mapper = SemanticBSDDMapper()
    assert mapper.map_property("   ") == []
