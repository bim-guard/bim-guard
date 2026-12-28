from __future__ import annotations

import csv
import io

from app.modules.contracts import ReportModel

_HEADERS = (
    "Element Type", "Element Name", "Element GUID", "Storey", "Rule Reference",
    "Rule Description", "Ruleset", "IFC Property", "Measured", "Required",
    "Difference", "Result", "Severity", "Reliability", "Citation",
    "Action Required", "Assignee Role", "Status", "Assigned To",
    "Resolved Date", "Notes",
)  # fmt: skip

_RESULT_LABEL = {"pass": "Pass", "fail": "Fail", "unable_to_verify": "Unable to Verify", "waived": "Waived"}


def render_report_csv(model: ReportModel) -> bytes:
    """Render every element-type sheet's rows into one flat, uncapped CSV."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_HEADERS)

    for sheet in model.element_type_sheets:
        for row in sheet.rows:
            writer.writerow(
                [
                    sheet.type_label,
                    row.element_name,
                    row.element_guid,
                    row.storey,
                    row.rule_reference,
                    row.rule_description,
                    row.ruleset_name,
                    row.ifc_property,
                    row.measured,
                    row.required,
                    row.difference,
                    _RESULT_LABEL.get(row.result, row.result),
                    row.severity,
                    row.reliability,
                    row.citation,
                    row.action_required,
                    row.assignee_role,
                    "Open" if row.result == "fail" else "",
                    "",
                    "",
                    "",
                ]
            )

    return buffer.getvalue().encode("utf-8-sig")
