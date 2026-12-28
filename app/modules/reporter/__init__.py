"""
reporter.py
--------------------
Generates reports from Module 4 compliance results.

Outputs:
  - CSV summary (one row per rule)
  - BCF topics for failed rules (written by bcf_generator)
  - Visual summary dict for the web UI
"""

import csv
import io
from collections import Counter

from app.modules.reporter.bcf_generator import Camera, Topic, generate_bcf

_SEVERITY_TO_PRIORITY = {"mandatory": "Critical", "recommended": "Major", "informational": "Minor"}


class ComplianceReporter:
    """Generates compliance reports from Module 4 results."""

    # ── Public API ────────────────────────────────────────────────────────────

    @staticmethod
    def _data_quality_text(failure: dict) -> str:
        """Return one "Data quality" line per caveat on a failing element, or "".

        A BCF topic is all a coordinator sees of a failure, so a caveat like
        "this proxy was only treated as a door because its name says so" has
        to travel with it -- otherwise the topic reads as a firm finding
        against a properly-typed element.
        """
        warnings = failure.get("data_quality_warnings") or []
        return "".join(f"\nData quality: {w}" for w in warnings)

    @staticmethod
    def _lowest_confidence_label(rule: dict) -> str:
        """The least-authoritative confidence category among a rule's evaluated
        elements — e.g. if even one element's value came from a geometry
        estimate, that's what a reviewer needs to see on the rule's summary
        row, not the best case among the rest.
        """
        elements = rule.get("all_elements") or []
        worst: dict | None = None
        for el in elements:
            confidence = el.get("property_confidence")
            if not confidence:
                continue
            if worst is None or confidence.get("rank", 0) > worst.get("rank", 0):
                worst = confidence
        return worst.get("label", "") if worst else ""

    def generate_csv_summary(self, compliance_results: list[dict]) -> str:
        """
        Return a CSV string — one row per rule — suitable for download.

        Columns: Rule Ref, Description, Target IFC, Property, Operator,
                 Expected, Unit, Severity, Status, Pass, Fail, Missing, Total,
                 Lowest Confidence
        """
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Rule Ref", "Description", "Target IFC Class",
            "Property Name", "Operator", "Expected Value", "Unit",
            "Severity", "Status",
            "Pass", "Fail", "Missing", "Total Elements",
            "Lowest Confidence",
        ])
        for r in compliance_results:
            if r.get("operator") == "between":
                expected = f"{r.get('value_min')}–{r.get('value_max')}"
            else:
                expected = str(r.get("check_value") or "")
            writer.writerow([
                r.get("rule_ref",      ""),
                r.get("rule_desc",     ""),
                r.get("target",        ""),
                r.get("property_name", ""),
                r.get("operator",      ""),
                expected,
                r.get("unit",          ""),
                r.get("severity",      ""),
                r.get("status",        ""),
                r.get("pass_count",    0),
                r.get("fail_count",    0),
                r.get("missing_count", 0),
                r.get("total_count",   0),
                self._lowest_confidence_label(r),
            ])
        return output.getvalue()

    def iter_csv_summary(self, compliance_results: list[dict]):
        """Yield CSV data incrementally for streaming downloads."""
        # Reuse one in-memory row buffer and flush it per emitted CSV row.
        row_buffer = io.StringIO()
        writer = csv.writer(row_buffer)

        writer.writerow(
            [
                "Rule Ref",
                "Description",
                "Target IFC Class",
                "Property Name",
                "Operator",
                "Expected Value",
                "Unit",
                "Severity",
                "Status",
                "Pass",
                "Fail",
                "Missing",
                "Total Elements",
                "Lowest Confidence",
            ]
        )
        yield row_buffer.getvalue()
        row_buffer.seek(0)
        row_buffer.truncate(0)

        for r in compliance_results:
            if r.get("operator") == "between":
                expected = f"{r.get('value_min')}–{r.get('value_max')}"
            else:
                expected = str(r.get("check_value") or "")

            writer.writerow(
                [
                    r.get("rule_ref", ""),
                    r.get("rule_desc", ""),
                    r.get("target", ""),
                    r.get("property_name", ""),
                    r.get("operator", ""),
                    expected,
                    r.get("unit", ""),
                    r.get("severity", ""),
                    r.get("status", ""),
                    r.get("pass_count", 0),
                    r.get("fail_count", 0),
                    r.get("missing_count", 0),
                    r.get("total_count", 0),
                    self._lowest_confidence_label(r),
                ]
            )
            yield row_buffer.getvalue()
            row_buffer.seek(0)
            row_buffer.truncate(0)

    def render_visual_report(
        self, compliance_results: list[dict], duration_seconds: float | None = None
    ) -> dict:
        """
        Return a summary dict for display in the web UI dashboard / analyze page.

        Args:
            compliance_results: Module 4's validate_metadata() output.
            duration_seconds: wall-clock time for the extraction + comparison
                phase (Module 2 + Module 4 combined), timed by the caller —
                Module 5 has no visibility into how long extraction took on
                its own, so it can't measure this itself.

        Returns:
            {total_rules, passed, failed, missing_data, no_elements,
             pass_rate, mandatory_failed, by_target, duration_seconds,
             elements_evaluated, unique_elements_evaluated, rules_with_elements}
        """
        total       = len(compliance_results)
        passed      = sum(1 for r in compliance_results if r.get("status") == "PASS")
        failed      = sum(1 for r in compliance_results if r.get("status") == "FAIL")
        missing     = sum(1 for r in compliance_results if r.get("status") in ("MISSING_DATA", "PARTIAL"))
        no_elem     = sum(1 for r in compliance_results if r.get("status") == "NO_ELEMENTS")
        mand_failed = sum(
            1 for r in compliance_results
            if r.get("status") == "FAIL" and r.get("severity") == "mandatory"
        )

        by_target: dict[str, dict] = {}
        elements_evaluated = 0
        unique_guids: set[str] = set()
        for r in compliance_results:
            t = r.get("target", "Unknown")
            if t not in by_target:
                by_target[t] = {"pass": 0, "fail": 0, "other": 0}
            s = r.get("status", "")
            if s == "PASS":
                by_target[t]["pass"] += 1
            elif s == "FAIL":
                by_target[t]["fail"] += 1
            else:
                by_target[t]["other"] += 1

            # Coverage: every element Module 2 matched to this rule was
            # actually evaluated (BIM-Guard never samples), so this is a
            # straightforward count/dedup, not a fraction against some
            # smaller "checked" subset.
            elements_evaluated += r.get("total_count", 0)
            for el in r.get("all_elements", []):
                guid = el.get("guid")
                if guid:
                    unique_guids.add(guid)

        return {
            "total_rules":      total,
            "passed":           passed,
            "failed":           failed,
            "missing_data":     missing,
            "no_elements":      no_elem,
            "mandatory_failed": mand_failed,
            "pass_rate":        round(100 * passed / total, 1) if total else 0,
            "by_target":        by_target,
            "duration_seconds":          duration_seconds,
            "elements_evaluated":        elements_evaluated,
            "unique_elements_evaluated": len(unique_guids),
            "rules_with_elements":       total - no_elem,
        }

    def bcf_topics_for_results(self, compliance_results: list[dict]) -> list[Topic]:
        """Return one BCF topic for each failing element of each failed rule.

        A rule that fails on six doors gives six topics, so that each one can
        be opened on its own element.
        """
        seen: Counter[str] = Counter()
        topics: list[Topic] = []
        for rule in compliance_results:
            if rule.get("status") != "FAIL":
                continue
            severity = str(rule.get("severity") or "mandatory")
            priority = _SEVERITY_TO_PRIORITY.get(severity, "Critical")
            for failure in rule.get("failures", []):
                key = f"{rule.get('ruleset_id') or ''}|{rule.get('rule_ref')}|{failure.get('guid')}"
                seen[key] += 1
                topics.append(
                    Topic(
                        id=key if seen[key] == 1 else f"{key}|{seen[key]}",
                        title=f"[{rule.get('rule_ref')}] {failure.get('element_name') or rule.get('rule_desc') or ''}",
                        description=self._topic_description(rule, failure),
                        priority=priority,
                        status="Open",
                        type="Issue",
                        labels=("BIM-Guard", severity, rule.get("target") or ""),
                        element=failure.get("guid") or "",
                        camera=Camera.facing(failure.get("position_mm")),
                    )
                )
        return topics

    def _topic_description(self, rule: dict, failure: dict) -> str:
        """Describe a failure, leaving out what is not known."""
        # `space` is direct IfcSpace containment, empty for most doors and
        # walls; the connected rooms say where the element is.
        rooms = failure.get("connected_room_labels") or failure.get("connected_rooms") or []
        fields = {
            "Element": failure.get("element_name"),
            "Property": rule.get("property_name"),
            "Storey": failure.get("storey"),
            "Room": failure.get("space") if failure.get("space") not in (None, "", "—") else ", ".join(rooms),
            "Issue": failure.get("reason"),
            "Source of the value": (failure.get("property_confidence") or {}).get("label"),
        }
        known = "\n".join(f"{name}: {value}" for name, value in fields.items() if value not in (None, "", "—"))
        return f"{rule.get('rule_desc') or ''}\n\n{known}{self._data_quality_text(failure)}"

    def generate_bcf_zip(self, compliance_results: list[dict]) -> bytes:
        """Return a BCF 2.1 archive of every failing element in compliance_results."""
        return generate_bcf(self.bcf_topics_for_results(compliance_results))
