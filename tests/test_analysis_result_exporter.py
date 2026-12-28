"""Result exports meet the requirements X1 to X15 of spec 08."""

import csv
import io
import json
import random
import re
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import analyze
from app.main import app
from app.modules.comparator.issue_schema import Issue, RiskBand
from app.modules.pipeline_io.analysis_result_exporter import (
    CSV_COLUMNS,
    FORMATS,
    MAX_RELATED_TOPICS,
    AnalysisFailed,
    citation_text,
    export,
)
from app.modules.rule_builder.ids_exporter import import_ids_ruleset
from app.services import analysis_runner
from app.services.arch_analysis_service import ArchAnalysisService
from app.services.bcf_importer import parse_bcfzip
from app.services.pipeline_services import AnalysisService, PipelineOrchestratorService
from app.services.report_artifacts import ReportArtifactService
from tests.bcf_checks import markups, open_valid_archive, viewpoints
from tests.fakes import MemoryTable

pytestmark = pytest.mark.export

DOOR = "2O2Fr$t4X7Zf8NOew3FL01"
WALL = "1hOSvn6df7F8_7GcBWlS8Z"

RULES = [
    {
        "rule_ref": "DR-001",
        "rule_desc": "Every door must be at least 800 mm wide.",
        "ruleset_id": "DOORS",
        "source_text": "Doors: 800 mm.",
        "target": "IfcDoor",
        "property_name": "OverallWidth",
        "operator": ">=",
        "check_value": 800,
        "severity": "mandatory",
        "status": "FAIL",
        "failures": [
            {
                "guid": DOOR,
                "element_name": "Front door",
                "element_type": "Single 762",
                "storey": "Level 1",
                "position_mm": [1000.0, 2000.0, 3000.0],
                "reason": "762.0 mm < required 800.0 mm",
                "data_quality_warnings": ["Width estimated from geometry."],
            }
        ],
    },
    {
        "rule_ref": "DR-016",
        "rule_desc": "Fire doors must close by themselves.",
        "target": "IfcDoor",
        "property_name": "SelfClosing",
        "operator": "unique_within_scope",
        "status": "MISSING_DATA",
        "missing_elements": [{"guid": DOOR, "element_name": "Front door", "storey": "—", "reason": "property not found"}],
    },
]


def analysed(rules=RULES, **extra) -> dict:
    """Return the result of an analysis with these rule results."""
    audit = AnalysisService().include_rule_results({}, rules, run_id="BGR-14")
    return {
        "project_id": 14,
        "rule_compliance": rules,
        "audit_issues": audit["issues"],
        "data_quality_issues": audit["data_quality_issues"],
        **extra,
    }


def finding(number=1, **values) -> Issue:
    defaults = {"id": f"F-{number}", "rule_id": "R", "element_id": DOOR, "title": "T", "mechanism": "CODE"}
    return Issue(**{**defaults, **values})


def rows_of(result: dict) -> list[dict[str, str]]:
    content, media_type, extension = export(result, "csv")
    assert (media_type, extension) == ("text/csv; charset=utf-8", "csv")
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


def json_of(result: dict) -> dict:
    return json.loads(export(result, "json")[0])


def topics_of(result: dict) -> list:
    return [markup.find("Topic") for markup in markups(open_valid_archive(export(result, "bcf")[0]))]


# ── All formats ───────────────────────────────────────────────────────────


def test_x01_most_severe_first_and_the_same_every_time():
    findings = [
        finding(n, band=band, element_id=element, created_at="T", updated_at="T")
        for n, (band, element) in enumerate((b, e) for b in RiskBand for e in (DOOR, WALL))
    ]
    expected = json_of({"audit_issues": findings})["findings"]
    assert [row["band"] for row in expected] == ["critical"] * 2 + ["high"] * 2 + ["medium"] * 2 + ["low"] * 2

    shuffled = findings[:]
    random.Random(1).shuffle(shuffled)
    for fmt in ("csv", "json"):
        first, second = (export({"audit_issues": rows}, fmt)[0] for rows in (findings, shuffled))
        stamp = rb'"exported_at": "[^"]*"'
        assert re.sub(stamp, b"", first) == re.sub(stamp, b"", second)
    first, second = (open_valid_archive(export({"audit_issues": r}, "bcf")[0]) for r in (findings, shuffled))
    stamp = rb"<CreationDate>[^<]*"
    assert [(n, re.sub(stamp, b"", d)) for n, d in first.items()] == [
        (n, re.sub(stamp, b"", d)) for n, d in second.items()
    ]


def test_x02_data_quality_findings_come_last_and_stand_apart():
    critical_gap = finding(9, mechanism="data_quality", band=RiskBand.CRITICAL)
    result = analysed()
    result["audit_issues"] = [critical_gap, *result["audit_issues"]]

    assert [row["data_quality"] for row in rows_of(result)] == ["no", "yes", "yes"]
    assert [topic.get("TopicType") for topic in topics_of(result)] == ["Issue", "Data quality", "Data quality"]
    for row in rows_of(result)[1:]:  # nothing was measured, so nothing is rated
        assert row["band"] == row["score"] == ""
    assert "This is not a violation" in topics_of(result)[-1].findtext("Description")


def test_x03_unknown_values_are_left_out():
    bare = finding(element_id="unknown", assignee_role="Unassigned", metadata={"storey": "—", "ruleset_id": None})
    result = {"audit_issues": [bare]}
    files = open_valid_archive(export(result, "bcf")[0])
    (topic,) = topics_of(result)

    for tag in ("DueDate", "AssignedTo", "DocumentReference", "RelatedTopic"):
        assert topic.find(tag) is None
    assert not re.search("Storey|Element|fix|Standards|Ruleset|None|—|unknown", topic.findtext("Description"))
    assert markups(files)[0].find("Header") is None
    assert viewpoints(files)[0].find("PerspectiveCamera") is None
    (row,) = rows_of(result)
    assert row["element"] == row["role"] == row["standards"] == row["check"] == ""
    assert not {"element_id", "assignee_role", "citations", "mitigation"} & json_of(result)["findings"][0].keys()


@pytest.mark.parametrize(
    ("citation", "expected"),
    [
        ({"standard": "S", "clause": "1.2", "reason": "why"}, "S Clause 1.2: why"),
        ({"standard": "", "clause": "1.2", "reason": "why"}, "Clause 1.2: why"),
        ({"standard": "S", "clause": "", "reason": "why"}, "S: why"),
        ({"reason": "why"}, "why"),
        ({"standard": "S", "clause": "1.2", "reason": ""}, "S Clause 1.2"),
        ({}, ""),
    ],
)
def test_x03_a_citation_says_only_what_is_known(citation, expected):
    assert citation_text(citation) == expected


# ── CSV ───────────────────────────────────────────────────────────────────


def test_x04_columns_are_fixed_and_filled():
    violation, gap = rows_of(analysed())
    assert tuple(violation) == CSV_COLUMNS
    assert violation == {
        "id": "RULE-0001",
        "element": DOOR,
        "rule": "DR-001",
        "mechanism": "IDS property validation",
        "band": "high",
        "score": "1.0",
        "title": "[DR-001] Every door must be at least 800 mm wide.",
        "description": "762.0 mm < required 800.0 mm",
        "mitigation": "Correct the IFC property and re-run the audit.",
        "role": "",
        "status": "open",
        "data_quality": "no",
        "check": "IfcDoor.OverallWidth",
        "standards": "DOORS Clause DR-001",
    }
    assert gap["check"] == "IfcDoor.SelfClosing"


def test_x04_text_is_utf_8():
    (row,) = rows_of({"audit_issues": [finding(title='باب "ضيق", ممر\u200cها')]})
    assert row["title"] == 'باب "ضيق", ممر\u200cها'


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t=", " =", "\r=", "\n=", "\x00=", "＝"])
def test_x05_text_cannot_become_a_formula(start):
    payload = f'{start}HYPERLINK("http://example.com")'
    (row,) = rows_of({"audit_issues": [finding(title=payload, element_id=payload, rule_id=payload, score=-1.5)]})
    for column in ("title", "element", "rule"):
        assert row[column].startswith("'")
    assert row["score"] == "-1.5"  # a number, not text


# ── JSON ──────────────────────────────────────────────────────────────────


def test_x06_json_separates_findings_from_missing_data():
    document = json_of(analysed())
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", document["exported_at"])
    assert (document["status"], document["error"]) == ("completed", None)
    assert [row["id"] for row in document["findings"]] == ["RULE-0001"]
    assert [row["id"] for row in document["data_quality_findings"]] == ["DATA-0001"]
    assert document["statistics"] == {
        "findings": 1,
        "critical": 0,
        "high": 1,
        "medium": 0,
        "low": 0,
        "data_quality_findings": 1,
        "rules_by_outcome": {"FAIL": 1, "MISSING_DATA": 1},
    }


def test_x06_no_findings_differs_from_a_failed_analysis():
    clean = json_of(analysed([]))
    failed = json_of({"compliance_error": "No model.", "audit_issues": []})
    assert (clean["status"], clean["findings"], clean["statistics"]["findings"]) == ("completed", [], 0)
    assert (failed["status"], failed["error"], failed["statistics"]) == ("failed", "No model.", None)
    for fmt in ("csv", "bcf", "ids"):
        with pytest.raises(AnalysisFailed, match="No model"):
            export({"compliance_error": "No model."}, fmt)


@pytest.mark.parametrize("problem", ["ifc_error", "rule_compliance_error"])
def test_x06_an_analysis_that_broke_halfway_counts_as_failed(monkeypatch, problem):
    monkeypatch.setattr(
        PipelineOrchestratorService,
        "orchestrate_workflow",
        lambda **_: {problem: "/secret/path", "audit_issues": []},
    )
    result = analysis_runner.run_analysis("architecture", 1)
    document = json_of(result)
    assert document["status"] == "failed"
    assert "secret" not in document["error"]


def test_x06_json_has_no_nan_and_survives_broken_text():
    odd = finding(title="\ud800 باب", metadata={"position_mm": (float("nan"), 1.0, 2.0)})
    content = export({"audit_issues": [odd]}, "json")[0]
    row = json.loads(content, parse_constant=pytest.fail)["findings"][0]
    assert row["title"] == "\ud800 باب"
    assert row["metadata"]["position_mm"] == [None, 1.0, 2.0]
    open_valid_archive(export({"audit_issues": [odd]}, "bcf")[0])


# ── BCF ───────────────────────────────────────────────────────────────────


def test_x07_one_topic_per_finding():
    same = [finding(n) for n in range(3)]  # the same rule and element three times
    assert len(topics_of({"audit_issues": same})) == 3
    assert len(topics_of(analysed())) == 2


def test_x07_a_topic_keeps_its_guid_when_other_findings_are_solved():
    wall = {**RULES[0], "failures": [{**RULES[0]["failures"][0], "guid": WALL}, *RULES[0]["failures"]]}
    before = {topic.find("Title").getparent().get("Guid") for topic in topics_of(analysed([wall]))}
    (after,) = topics_of(analysed([RULES[0]]))
    assert after.get("Guid") in before
    (other_project,) = topics_of(analysed([RULES[0]], project_id=15))
    assert other_project.get("Guid") != after.get("Guid")


def test_x08_the_description_stands_alone():
    violation, gap = (topic.findtext("Description") for topic in topics_of(analysed()))
    assert violation == (
        "762.0 mm < required 800.0 mm\n\n"
        "Element: Front door\nType: Single 762\nIFC class checked: IfcDoor\n"
        f"ElementGUID: {DOOR}\nStorey: Level 1\n\n"
        "Severity: High\nRule: DR-001\nRuleset: DOORS\nProperty: OverallWidth\n"
        "Caution: Width estimated from geometry.\n\n"
        "Standards cited:\n- DOORS Clause DR-001: Doors: 800 mm.\n\n"
        "Suggested fix: Correct the IFC property and re-run the audit."
    )
    assert "Storey" not in gap and "Type:" not in gap


def test_x09_bands_become_priorities_and_missing_data_has_its_own_type():
    findings = [finding(n, band=band) for n, band in enumerate(RiskBand)]
    topics = topics_of({"audit_issues": [*findings, finding(9, mechanism="data_quality")]})
    assert [(topic.get("TopicType"), topic.findtext("Priority")) for topic in topics] == [
        ("Issue", "Critical"),
        ("Issue", "Major"),
        ("Issue", "Normal"),
        ("Issue", "Minor"),
        ("Data quality", None),
    ]


def test_x10_source_files_are_named_without_their_folder():
    files = open_valid_archive(export(analysed(source_files=["C:\\private\\house.ifc"]), "bcf")[0])
    for markup in markups(files):
        assert [node.text for node in markup.findall("Header/File/Filename")] == ["house.ifc"]


def test_x11_one_document_reference_per_standard_and_clause():
    citations = [
        {"standard": "S", "clause": "1", "reason": "a"},
        {"standard": "S", "clause": "1", "reason": "b"},
        {"standard": "S", "clause": "2"},
        {"standard": "", "clause": ""},
    ]
    (topic,) = topics_of({"audit_issues": [finding(citations=citations)]})
    references = topic.findall("DocumentReference")
    assert [node.findtext("Description") for node in references] == ["S Clause 1: a", "S Clause 2"]
    assert all(node.find("ReferencedDocument") is None for node in references)


def test_x12_topics_of_one_element_are_linked_up_to_a_limit():
    findings = [finding(n, rule_id=f"R{n}") for n in range(MAX_RELATED_TOPICS + 5)]
    alone = finding(99, element_id=WALL)
    unknown = [finding(n, element_id="unknown") for n in (100, 101)]
    topics = topics_of({"audit_issues": [*findings, alone, *unknown]})
    linked = {topic.get("Guid"): [node.get("Guid") for node in topic.findall("RelatedTopic")] for topic in topics}

    counts = sorted(len(related) for related in linked.values())
    assert counts == [0, 0, 0] + [MAX_RELATED_TOPICS] * len(findings)
    assert all(guid not in related for guid, related in linked.items())


def test_x13_labels_name_the_mechanism_band_and_ruleset():
    (topic, _) = topics_of(analysed())
    assert [node.text for node in topic.findall("Labels")] == ["IDS property validation", "High", "Ruleset:DOORS"]


def test_x14_the_finding_is_attached_as_json():
    result = analysed()
    files = open_valid_archive(export(result, "bcf")[0])
    topic = markups(files)[0].find("Topic")
    attached = json.loads(files[f"{topic.get('Guid')}/{topic.findtext('BimSnippet/Reference')}"])
    expected = json_of(result)["findings"][0]
    for stamp in ("created_at", "updated_at"):
        del attached[stamp], expected[stamp]
    assert attached == expected


# ── IDS ───────────────────────────────────────────────────────────────────


def test_x15_rules_go_through_the_ids_exporter():
    content, media_type, extension = export(analysed(), "ids")
    assert (media_type, extension) == ("application/xml", "ids")
    (rule,) = import_ids_ruleset(content.decode())  # IDS cannot express unique_within_scope
    assert (rule["reference"], rule["target_ifc_class"], rule["property_name"]) == ("DR-001", "IfcDoor", "OverallWidth")
    assert (rule["operator"], rule["check_value"]) == (">=", 800)

    with pytest.raises(ValueError, match="no rules"):
        export({}, "ids")


# ── Acceptance and callers ────────────────────────────────────────────────


def test_a_result_without_findings_is_valid_in_every_format():
    passed = {**RULES[0], "status": "PASS", "failures": []}
    result = analysed([passed])
    assert rows_of(result) == []
    assert export(result, "csv")[0].decode("utf-8-sig").strip() == ",".join(CSV_COLUMNS)
    assert json_of(result)["findings"] == []
    assert topics_of(result) == []
    assert len(import_ids_ruleset(export(result, "ids")[0].decode())) == 1


def test_an_unknown_format_lists_the_valid_ones():
    with pytest.raises(ValueError, match="csv, json, bcf, ids"):
        export({}, "docx")


def test_the_importer_reads_an_export_back():
    violation, _ = sorted(parse_bcfzip(export(analysed(), "bcf")[0]), key=lambda topic: topic["priority"])
    assert violation["title"] == "[DR-001] Every door must be at least 800 mm wide."
    assert violation["component_guids"] == [DOOR]
    (viewpoint,) = violation["viewpoints"]
    assert viewpoint["components"]["selection"] == [{"ifc_guid": DOOR}]
    assert viewpoint["perspective_camera"] is not None


@pytest.mark.parametrize("fmt", FORMATS)
def test_the_endpoint_sends_the_file(monkeypatch, fmt):
    monkeypatch.setattr(analyze, "run_analysis", lambda slug, project_id: analysed())
    response = TestClient(app).get("/api/analyze/export", params={"project_id": 14, "fmt": fmt})
    assert response.status_code == 200
    assert f"project-14.{fmt}" in response.headers["content-disposition"]
    assert response.content


def test_the_endpoint_reports_problems(monkeypatch):
    monkeypatch.setattr(analyze, "run_analysis", lambda slug, project_id: {"compliance_error": "No model."})
    client = TestClient(app)
    responses = {
        fmt: client.get("/api/analyze/export", params={"project_id": 14, "fmt": fmt})
        for fmt in ("csv", "json", "docx")
    }
    assert {fmt: response.status_code for fmt, response in responses.items()} == {"csv": 409, "json": 200, "docx": 400}
    assert "csv, json, bcf, ids" in responses["docx"].json()["detail"]


def test_the_endpoint_checks_project_access(monkeypatch):
    monkeypatch.setattr(analyze, "run_analysis", lambda *_: pytest.fail("analysed without access"))

    def refuse(project_id):
        raise HTTPException(status_code=404)

    with pytest.raises(HTTPException):
        analyze.export_analysis_report(14, refuse, "architecture", "csv")


def test_an_analysis_saves_a_bcf_file(monkeypatch):
    saved = {}

    class Storage:
        def save_upload(self, filename, content, subdir):
            saved.update(filename=filename, content=content, subdir=subdir)
            return "sb://bucket/file"

    outcome = analysed(source_files=["house.ifc"], project={"name": "House"})
    monkeypatch.setattr(PipelineOrchestratorService, "orchestrate_workflow", lambda **_: outcome)
    reports = ReportArtifactService(storage=Storage(), table=MemoryTable())
    tables = {"projects_service": object(), "rules_service": object(), "documents_service": object()}
    service = ArchAnalysisService(report_service=reports, **tables)

    response = service.run_analysis(14)

    artifact = reports.get_bcf(response.bcf_artifact_id)
    assert (artifact["project_id"], artifact["issue_count"]) == (14, 1)  # the gap is no violation
    assert saved["subdir"] == "reports/bcf"
    assert len(markups(open_valid_archive(saved["content"]))) == 2


def test_the_viewer_relies_on_two_texts_of_the_export():
    """bcf-filter.js finds an element's topics, and sets aside missing data, by these."""
    source = (Path(__file__).parent.parent / "static/js/viewer/bcf-filter.js").read_text(encoding="utf-8")
    violation, gap = topics_of(analysed())
    assert f"ElementGUID: {DOOR}" in violation.findtext("Description") and "`ElementGUID: ${" in source
    assert gap.get("TopicType") == "Data quality" and 'TopicType="Data quality"' in source
