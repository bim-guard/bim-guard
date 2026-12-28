"""Rule-backed findings name their ruleset in BCF issues.

``AnalysisService.include_rule_results`` turns failing DB rules into findings.
The ruleset each rule belongs to is stored on the rule itself, so it is carried
into the finding's details and written to the BCF file as a ``Ruleset:`` line in the topic description and a ``Ruleset:<id>`` label.
A rule with no ruleset gets neither, rather than a blank line.

Run: uv run pytest tests/test_bcf_ruleset_id.py -v
"""

from __future__ import annotations

import pytest
import io
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from app.modules.pipeline_io.analysis_result_exporter import export
from app.services.pipeline_services import AnalysisService

RUN_ID = "RULESET-RUN"


def rule_result(**overrides: Any) -> dict[str, Any]:
    """Build a failing comparator-shaped rule result with one failing element."""
    result: dict[str, Any] = {
        "status": "FAIL",
        "rule_ref": "9.8.2.1",
        "rule_desc": "Door width must comply",
        "severity": "mandatory",
        "property_name": "OverallWidth",
        "target": "IfcDoor",
        "ruleset_id": "PART9-TEST",
        "failures": [{"guid": "DOOR-001", "reason": "Width below 860 mm"}],
    }
    result.update(overrides)
    return result


def merged(rule: dict[str, Any]) -> dict[str, Any]:
    """Run one rule result through include_rule_results and return the audit result."""
    service = AnalysisService()
    audit: dict[str, Any] = {"issues": []}
    return service.include_rule_results(audit, [rule], run_id=RUN_ID)


def archive_topics(audit: dict[str, Any]) -> list[ET.Element]:
    """Export an audit result as BCF and return every ``Topic`` element."""
    content, _, _ = export({"audit_issues": audit["issues"]}, "bcf")
    archive = zipfile.ZipFile(io.BytesIO(content))
    return [
        ET.fromstring(archive.read(name)).find("Topic")
        for name in archive.namelist()
        if name.endswith("markup.bcf")
    ]


def labels_of(topic: ET.Element) -> list[str]:
    """Return a topic's label texts."""
    return [label.text for label in topic.findall("Labels")]


class TestFindingCarriesTheRulesetItsRuleStores:
    """include_rule_results reads the ruleset from the rule, never from code."""

    def test_ruleset_lands_in_details(self):
        (issue,) = merged(rule_result())["issues"]

        assert issue["details"]["ruleset_id"] == "PART9-TEST"


class TestArchiveNamesTheRuleset:
    """The BCF file names the ruleset in the description and a label."""

    def test_label_and_description_reach_the_archive(self):
        (topic,) = archive_topics(merged(rule_result()))

        assert "Ruleset:PART9-TEST" in labels_of(topic)
        assert "Ruleset: PART9-TEST" in topic.find("Description").text

    @pytest.mark.parametrize("ruleset_id", [None, "   "])
    def test_no_ruleset_means_no_mention_of_one(self, ruleset_id):
        (topic,) = archive_topics(merged(rule_result(ruleset_id=ruleset_id)))

        assert not any(label.startswith("Ruleset") for label in labels_of(topic))
        assert "Ruleset" not in topic.find("Description").text
