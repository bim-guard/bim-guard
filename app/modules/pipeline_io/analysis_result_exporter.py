"""Turn an analysis result into a CSV, JSON, BCF or IDS file (spec 08).

The result is the mapping that ``analysis_runner.run_analysis`` returns.
Findings that could not be checked for lack of data are kept apart from
violations in every format, and an unknown value is left out, never guessed.
"""

from __future__ import annotations

import csv
import io
import json
import math
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import PureWindowsPath
from typing import Any

from app.modules.comparator.issue_schema import Issue, RiskBand
from app.modules.reporter.bcf_generator import (
    Camera,
    DocumentReference,
    Topic,
    generate_bcf,
    is_ifc_guid,
)

#: The mechanism of findings about missing information.
DATA_QUALITY = "data_quality"

CSV_COLUMNS = (
    "id",
    "element",
    "rule",
    "mechanism",
    "band",
    "score",
    "title",
    "description",
    "mitigation",
    "role",
    "status",
    "data_quality",
    "check",
    "standards",
)

PRIORITIES = {
    RiskBand.CRITICAL: "Critical",
    RiskBand.HIGH: "Major",
    RiskBand.MEDIUM: "Normal",
    RiskBand.LOW: "Minor",
}

MAX_RELATED_TOPICS = 10

_SEVERITY_ORDER = list(PRIORITIES)
_PLACEHOLDERS = {"", "—", "unknown", "unassigned"}
_FORMULA_STARTS = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
#: Operators that an IDS property requirement can express.
_IDS_OPERATORS = {"exists", "not_exists", "=", "==", ">", ">=", "<", "<=", "between"}


class AnalysisFailed(ValueError):
    """The analysis did not finish, so its findings cannot be exported as complete."""


def export(result: Mapping[str, Any], fmt: str) -> tuple[bytes, str, str]:
    """Return an analysis result as ``(content, media type, file extension)``.

    Raises:
        AnalysisFailed: if the analysis failed. JSON reports the failure instead.
        ValueError: if the format is unknown, or there are no rules to write as IDS.
    """
    if fmt not in _FORMATS:
        raise ValueError(f"Unknown export format {fmt!r}. Use one of: {', '.join(FORMATS)}.")
    error = analysis_error(result)
    if error and fmt != "json":
        raise AnalysisFailed(f"The analysis failed, so there is nothing to export: {error}")
    write, media_type = _FORMATS[fmt]
    return write(result), media_type, fmt


def analysis_error(result: Mapping[str, Any]) -> str | None:
    """Return why the analysis failed, or None if it finished."""
    return str(result.get("compliance_error") or "") or None


def split_findings(result: Mapping[str, Any]) -> tuple[list[Issue], list[Issue]]:
    """Return ``(violations, data-quality findings)``, each with the most severe first."""
    rows = [*(result.get("audit_issues") or ()), *(result.get("data_quality_issues") or ())]
    findings = [row if isinstance(row, Issue) else Issue.from_mapping(row) for row in rows]
    findings.sort(key=_order)
    return (
        [finding for finding in findings if not _is_data_quality(finding)],
        [finding for finding in findings if _is_data_quality(finding)],
    )


def _is_data_quality(finding: Issue) -> bool:
    return finding.mechanism == DATA_QUALITY


def _order(finding: Issue) -> tuple:
    severity = 0 if _is_data_quality(finding) else _SEVERITY_ORDER.index(finding.band)
    return severity, finding.rule_id, finding.element_id, finding.id, finding.title


def _known(value: object) -> str:
    """Return a value as text, or "" if it only stands for a missing one."""
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in _PLACEHOLDERS else text


# ── Standards ─────────────────────────────────────────────────────────────


def citation_source(citation: Mapping[str, Any]) -> str:
    """Return the standard and clause of a citation, as far as they are known."""
    clause = _known(citation.get("clause"))
    return " ".join(part for part in (_known(citation.get("standard")), clause and f"Clause {clause}") if part)


def citation_text(citation: Mapping[str, Any]) -> str:
    """Return a citation as one line of text, as far as it is known."""
    return ": ".join(part for part in (citation_source(citation), _known(citation.get("reason"))) if part)


def _citations_by_source(finding: Issue) -> dict[str, str]:
    """Return the text of each standard and clause cited, once each."""
    cited: dict[str, str] = {}
    for citation in finding.citations:
        text = citation_text(citation)
        if text:
            cited.setdefault(citation_source(citation) or text, text)
    return cited


# ── CSV ───────────────────────────────────────────────────────────────────


def _csv(result: Mapping[str, Any]) -> bytes:
    violations, data_quality = split_findings(result)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for finding in violations + data_quality:
        writer.writerow(map(_safe_cell, _csv_row(finding)))
    # The byte order mark makes Excel read the file as UTF-8.
    return buffer.getvalue().encode("utf-8-sig", errors="replace")


def _csv_row(finding: Issue) -> tuple:
    unchecked = _is_data_quality(finding)
    details = finding.metadata
    check = _known(details.get("check_type")) or ".".join(
        part for part in (_known(details.get("target")), _known(details.get("property_name"))) if part
    )
    return (
        finding.id,
        _known(finding.element_id),
        finding.rule_id,
        finding.mechanism,
        "" if unchecked else finding.band.value,
        "" if unchecked else finding.score,
        finding.title,
        finding.description or "",
        finding.mitigation,
        _known(finding.assignee_role),
        finding.status,
        "yes" if unchecked else "no",
        check,
        "; ".join(_citations_by_source(finding)),
    )


def _safe_cell(value: object) -> object:
    """Stop a spreadsheet from running text as a formula. Numbers stay numbers."""
    if not isinstance(value, str):
        return value
    text = "".join(char for char in value if char in "\n\t" or unicodedata.category(char) != "Cc")
    return f"'{text}" if text.lstrip().startswith(_FORMULA_STARTS) else text


# ── JSON ──────────────────────────────────────────────────────────────────


def _json(result: Mapping[str, Any]) -> bytes:
    violations, data_quality = split_findings(result)
    error = analysis_error(result)
    document = {
        "exported_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "failed" if error else "completed",
        "error": error,
        "statistics": None if error else _statistics(result, violations, data_quality),
        "findings": [_finding_data(finding) for finding in violations],
        "data_quality_findings": [_finding_data(finding) for finding in data_quality],
    }
    return _json_text(document).encode(errors="backslashreplace")


def _statistics(result: Mapping[str, Any], violations: list[Issue], data_quality: list[Issue]) -> dict[str, Any]:
    bands = Counter(finding.band for finding in violations)
    rules = result.get("rule_compliance")
    return {
        "findings": len(violations),
        **{band.value: bands[band] for band in _SEVERITY_ORDER},
        "data_quality_findings": len(data_quality),
        # Without this, "no findings" could also mean that no rule was applied.
        "rules_by_outcome": None if rules is None else dict(sorted(Counter(r["status"] for r in rules).items())),
    }


def _finding_data(finding: Issue) -> dict[str, Any]:
    """Return a finding with only the fields that hold information."""
    data = asdict(finding) | {
        "element_id": _known(finding.element_id),
        "assignee_role": _known(finding.assignee_role),
    }
    if _is_data_quality(finding):  # nothing was measured, so nothing was rated
        del data["band"], data["score"]
    return {key: value for key, value in data.items() if value not in (None, "", [], {})}


def _json_text(value: object) -> str:
    return json.dumps(_without_nan(value), ensure_ascii=False, indent=2, default=str)


def _without_nan(value: object) -> object:
    """Replace NaN and infinity, which JSON does not have, with null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {key: _without_nan(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_without_nan(item) for item in value]
    return value


# ── BCF ───────────────────────────────────────────────────────────────────


def _bcf(result: Mapping[str, Any]) -> bytes:
    violations, data_quality = split_findings(result)
    findings = violations + data_quality
    project_id = _known(result.get("project_id"))
    ids = _topic_ids(project_id, findings)

    by_element: dict[str, list[str]] = defaultdict(list)
    for topic_id, finding in zip(ids, findings, strict=True):
        if is_ifc_guid(finding.element_id):
            by_element[finding.element_id].append(topic_id)

    source_files = [PureWindowsPath(name).name for name in result.get("source_files") or ()]
    topics = [
        _topic(topic_id, finding, source_files, by_element[finding.element_id])
        for topic_id, finding in zip(ids, findings, strict=True)
    ]
    return generate_bcf(topics, project_id=project_id)


def _topic_ids(project_id: str, findings: Iterable[Issue]) -> list[str]:
    """Return an id for each finding that stays the same when the model is analysed again.

    A finding's own id is a running number, which shifts when another finding
    is solved. The project, ruleset, rule and element do not. A counter tells
    apart the rare findings that share all four.
    """
    seen: Counter[str] = Counter()
    ids = []
    for finding in findings:
        parts = (project_id, finding.metadata.get("ruleset_id") or "", finding.rule_id, finding.element_id)
        key = "|".join(map(str, parts))
        seen[key] += 1
        ids.append(key if seen[key] == 1 else f"{key}|{seen[key]}")
    return ids


def _topic(topic_id: str, finding: Issue, source_files: list[str], same_element: list[str]) -> Topic:
    unchecked = _is_data_quality(finding)
    ruleset = _known(finding.metadata.get("ruleset_id"))
    others = [other for other in same_element[: MAX_RELATED_TOPICS + 1] if other != topic_id]
    return Topic(
        id=topic_id,
        title=finding.title or finding.rule_id,
        description=_describe(finding),
        priority="" if unchecked else PRIORITIES[finding.band],
        status=finding.status.capitalize(),
        type="Data quality" if unchecked else "Issue",
        assigned_to=_known(finding.assignee_role),
        labels=[
            finding.mechanism,
            "" if unchecked else finding.band.value.capitalize(),
            ruleset and f"Ruleset:{ruleset}",
        ],
        element=finding.element_id,
        camera=Camera.facing(finding.metadata.get("position_mm")),
        source_files=source_files,
        document_references=[DocumentReference(text) for text in _citations_by_source(finding).values()],
        related_topics=others[:MAX_RELATED_TOPICS],
        snippet=_json_text(_finding_data(finding)),
    )


def _describe(finding: Issue) -> str:
    """Return a text that explains the finding without BIM-Guard at hand."""
    unchecked = _is_data_quality(finding)
    details = finding.metadata
    element = _lines(
        ("Element", details.get("element_name")),
        ("Type", details.get("element_type")),
        ("IFC class checked", details.get("target")),
        # The 3D viewer finds the topic of an element by this line.
        ("ElementGUID", finding.element_id if is_ifc_guid(finding.element_id) else None),
        ("Storey", details.get("storey")),
    )
    assessment = _lines(
        ("Assessment", "Not checked, for lack of data. This is not a violation." if unchecked else None),
        ("Severity", None if unchecked else finding.band.value.capitalize()),
        ("Rule", finding.rule_id),
        ("Ruleset", details.get("ruleset_id")),
        ("Property", details.get("property_name")),
        ("Source of the value", details.get("value_source")),
        *(("Caution", warning) for warning in details.get("warnings") or ()),
    )
    standards = "\n".join(f"- {text}" for text in _citations_by_source(finding).values())
    sections = (
        finding.description,
        element,
        assessment,
        standards and f"Standards cited:\n{standards}",
        _lines(("Suggested fix", finding.mitigation)),
    )
    return "\n\n".join(section for section in sections if section)


def _lines(*fields: tuple[str, object]) -> str:
    return "\n".join(f"{name}: {_known(value)}" for name, value in fields if _known(value))


# ── IDS ───────────────────────────────────────────────────────────────────


def _ids(result: Mapping[str, Any]) -> bytes:
    """Return the checked rules as IDS, without those that IDS cannot express."""
    from app.modules.rule_builder.ids_exporter import build_ids_document  # slow to import

    rows = [
        rule
        | {
            "reference": rule.get("rule_ref"),
            "rule_category": "property_check",
            "target_ifc_class": rule.get("target"),
        }
        for rule in result.get("rule_compliance") or ()
        if rule.get("operator") in _IDS_OPERATORS
    ]
    if not rows:
        raise ValueError("The analysis applied no rules that can be written as IDS.")
    return build_ids_document(rows).encode()


_FORMATS: dict[str, tuple[Callable[[Mapping[str, Any]], bytes], str]] = {
    "csv": (_csv, "text/csv; charset=utf-8"),
    "json": (_json, "application/json"),
    "bcf": (_bcf, "application/octet-stream"),
    "ids": (_ids, "application/xml"),
}

FORMATS = tuple(_FORMATS)
