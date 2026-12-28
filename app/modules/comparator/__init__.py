"""
comparator.py
----------------------
Compares IFC property values extracted by Module 2 against the rule library.

For each rule:
  - Applies operator + threshold(s) to every matching element
  - Returns PASS / FAIL / MISSING_DATA / PARTIAL / NO_ELEMENTS per rule
  - Collects per-element failure details for Module 5 reporting

Operators: >= <= > < == != between exists not_exists matches documented
           field_consistency unique_within_scope

`exists`/`not_exists` treat a missing property as FAIL — use them for fields
that must always be authored (e.g. GlobalId). `documented` is for fields that
are frequently left blank by authoring tools and aren't being checked against
a real threshold here: a present value (of any kind) is PASS, and a missing
one flows through the normal actual-is-None path below as MISSING_DATA/
PARTIAL rather than an asserted FAIL.
"""

import re
from typing import Any

from bimguard_core._helpers.room_types import (
    ROOM_SCOPE_KEYS,
    ROOM_TYPES,
    UNKNOWN_ROOM_TYPE,
    name_mentions,
)

from app.modules.property_confidence import classify_property_confidence

# Case-insensitive string forms a rule's check_value might use for a boolean
# IFC property (IsExternal, SelfClosing, SmokeStop, HandicapAccessible, …).
_BOOL_ALIASES = {"true": True, "false": False, "yes": True, "no": False}

#: IFC's enumeration placeholder for "the model does not say". It is a
#: value the exporter wrote, so it reads as present, but it states nothing.
_NOT_DEFINED = "NOTDEFINED"


def _is_not_defined(value) -> bool:
    """Whether ``value`` is the IFC NOTDEFINED placeholder (any case)."""
    return isinstance(value, str) and value.strip().upper() == _NOT_DEFINED

#: Answers to "is this element connected to the rooms a rule names?"
MATCH, NO_MATCH, UNDETERMINED = "MATCH", "NO_MATCH", "UNDETERMINED"


class ComplianceComparator:
    """Validates IFC model data against the BIMGuard rule library."""

    # ── Public API ────────────────────────────────────────────────────────────

    def validate_metadata(self, extraction_results: list[dict]) -> list[dict]:
        """
        Main entry point. Takes IFCReader.extract_for_compliance() output
        and returns one compliance record per rule.

        Args:
            extraction_results: list[dict] from Module 2

        Returns:
            list[dict] with status, counts, and per-element failures
        """
        results = []
        for item in extraction_results:
            result = self._evaluate_rule(item)
            # Notes about the rule's own scope (e.g. a room it names that the
            # model does not have). Set here so every path -- including a rule
            # that matched no elements at all -- carries them.
            result["scope_warnings"] = list(item.get("scope_warnings") or [])
            results.append(result)
        return results

    def check_naming_conventions(self, elements: list, patterns: list[str]) -> list[dict]:
        """Check element names against regex naming patterns."""
        issues = []
        for el in elements:
            name = el.get("name", "")
            for pattern in patterns:
                try:
                    if not re.fullmatch(pattern, name):
                        issues.append({"guid": el.get("guid"), "name": name,
                                       "pattern": pattern, "status": "FAIL"})
                except re.error:
                    pass
        return issues

    def check_spatial_clearances(self, extraction_results: list[dict]) -> list[dict]:
        """Evaluate spatial clearance rules — delegates to validate_metadata."""
        clearance = [r for r in extraction_results if r.get("operator") == "between"]
        return self.validate_metadata(clearance)

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _missing_record(el: dict) -> dict:
        return {
            "element_name": el.get("name", ""),
            "guid": el.get("guid", ""),
            "storey": el.get("storey") or "—",
            "space": el.get("space") or "—",
        }

    @staticmethod
    def _rollup_rule_status(
        fail_count: int,
        missing_count: int,
        pass_count: int,
        not_applicable_count: int,
    ) -> str:
        if fail_count > 0:
            return "FAIL"
        if missing_count > 0 and pass_count == 0:
            return "MISSING_DATA"
        if missing_count > 0:
            return "PARTIAL"
        if pass_count > 0:
            return "PASS"
        if not_applicable_count > 0:
            return "NOT_APPLICABLE"
        return "PASS"

    def _evaluate_element(
        self,
        el: dict,
        *,
        operator: str,
        check_val,
        val_min,
        val_max,
        unit: str,
        name_pattern: str,
        compare_property: str,
        property_name: str,
        rule_names_not_defined: bool,
    ) -> tuple[str, Any, str]:
        """Evaluate a single in-scope element, returning (status, actual, reason)."""
        actual = el.get("actual_value")

        if _is_not_defined(actual) and not rule_names_not_defined:
            return "MISSING", actual, "value is NOTDEFINED in the model"

        if operator in ("exists", "not_exists"):
            present = actual is not None
            wanted = operator == "exists"
            if present == wanted:
                return "PASS", actual, ""
            reason = (
                (el.get("missing_reason") or "property missing")
                if wanted
                else "property should not exist"
            )
            return "FAIL", actual, reason

        if operator == "field_consistency":
            compare_val = el.get("resolved_compare_value")
            derived = self._apply_name_pattern(actual, name_pattern) if actual is not None else None
            if derived is None or compare_val is None:
                which = property_name if derived is None else compare_property
                return "MISSING", actual, f"{which} not found"
            ok = str(derived).strip().casefold() == str(compare_val).strip().casefold()
            reason = (
                ""
                if ok
                else f'{property_name}="{derived}" does not match {compare_property}="{compare_val}"'
            )
            return ("PASS" if ok else "FAIL"), actual, reason

        if actual is None:
            return "MISSING", actual, el.get("missing_reason") or "property not found"

        el_val_min = el.get("resolved_value_min")
        el_val_min = el_val_min if el_val_min is not None else val_min
        el_val_max = el.get("resolved_value_max")
        el_val_max = el_val_max if el_val_max is not None else val_max

        passed, reason = self._compare(operator, actual, check_val, el_val_min, el_val_max, unit)
        if passed:
            return "PASS", actual, ""
        return "FAIL", actual, reason

    def _evaluate_rule(self, item: dict) -> dict:
        operator = item.get("operator", "")
        check_val = item.get("check_value")
        val_min = item.get("value_min")
        val_max = item.get("value_max")
        unit = item.get("unit", "")
        elements = item.get("elements", [])

        if operator == "unique_within_scope":
            return self._evaluate_uniqueness_rule(item)

        if not elements:
            return self._result(item, "NO_ELEMENTS", 0, 0, 0, 0, [], [], [])

        scope = item.get("applies_when") or {}

        not_applicable_count = 0
        pass_count = fail_count = missing_count = 0
        undetermined_notes: list[str] = []
        failures: list[dict] = []
        missing_elements: list[dict] = []
        all_elements: list[dict] = []

        name_pattern = str(item.get("name_pattern") or "")
        compare_property = str(item.get("compare_property") or "")
        property_name = str(item.get("property_name") or "")
        rule_names_not_defined = _NOT_DEFINED in str(check_val).upper()

        for el in elements:
            actual = el.get("actual_value")
            scope_notes: list[str] = []
            if scope:
                in_scope, scope_notes = self._in_room_scope(scope, el)
                if not in_scope:
                    not_applicable_count += 1
                    all_elements.append(
                        self._entry(el, actual, "NOT_APPLICABLE", "outside rule scope", [])
                    )
                    continue
                undetermined_notes += scope_notes

            outcome_tag, actual, reason = self._evaluate_element(
                el,
                operator=operator,
                check_val=check_val,
                val_min=val_min,
                val_max=val_max,
                unit=unit,
                name_pattern=name_pattern,
                compare_property=compare_property,
                property_name=property_name,
                rule_names_not_defined=rule_names_not_defined,
            )

            if outcome_tag == "MISSING":
                missing_count += 1
                missing_elements.append(self._missing_record(el))
            elif outcome_tag == "PASS":
                pass_count += 1
            else:
                fail_count += 1
                failures.append(self._failure(el, actual, reason, scope_notes))

            all_elements.append(self._entry(el, actual, outcome_tag, reason, scope_notes))

        status = self._rollup_rule_status(
            fail_count, missing_count, pass_count, not_applicable_count
        )
        result = self._result(
            item,
            status,
            pass_count,
            fail_count,
            missing_count,
            len(elements),
            failures,
            missing_elements,
            all_elements,
        )
        result["not_applicable_count"] = not_applicable_count
        result["undetermined_predicates"] = sorted(set(undetermined_notes))
        return result

    # ── Room scope ────────────────────────────────────────────────────────────

    def _in_room_scope(self, scope: dict, el: dict) -> tuple[bool, list[str]]:
        """Whether a rule covers this element, with a note for anything undecided.

        Placeholder: only room conditions are supported. See specs 02 and 04.
        """
        notes = []
        for key, wanted in scope.items():
            if key not in ROOM_SCOPE_KEYS:
                notes.append(f"Scope condition {key!r} is not supported yet.")
                continue
            answer, note = self._room_predicate(key, wanted, el)
            if answer == NO_MATCH:
                return False, []
            if answer == UNDETERMINED:
                notes.append(note)
        return True, notes

    @staticmethod
    def _room_predicate(key: str, expected, el: dict) -> tuple[str, str]:
        """Evaluate a room-scope predicate against the rooms an element connects to.

        An element can bound several rooms (a door joins two), so the type
        predicates read as follows over the set of connected room types:

          room_type_any_of   MATCH when at least one connected room is of a listed type
          room_type_all_of   MATCH when every listed type is among the connected rooms
          room_type_none_of  MATCH when no connected room is of a listed type
          room_name_any_of   MATCH when a connected room's name contains a listed text

        A connected room that could not be typed (``UNKNOWN_ROOM_TYPE``) is what
        makes this tri-state. It might be the very type the rule names, so once
        the known rooms have not settled the question the answer is UNDETERMINED,
        not NO_MATCH -- an untyped room must never silently take an element out
        of scope, nor silently keep it out of a ``none_of``.
        """
        wanted = expected if isinstance(expected, list) else [expected]
        wanted_cf = {str(w).strip().casefold() for w in wanted if str(w).strip()}
        reason = el.get("room_link_note") or "connected rooms not resolved on element"
        if not wanted_cf:
            return UNDETERMINED, f"{key} names no room"

        if key == "room_name_any_of":
            names = el.get("connected_rooms")
            if names is None:
                return UNDETERMINED, f"{key}: {reason}"
            for name in names:
                text = str(name).strip().casefold()
                if text in wanted_cf or any(w in text for w in wanted_cf):
                    return MATCH, ""
            return NO_MATCH, ""

        types = el.get("connected_room_types")
        if types is None:
            return UNDETERMINED, f"{key}: {reason}"
        # A label in the vocabulary is a synonym-aware type. Any other label a
        # rule names is matched against the room names literally, so a model
        # may call its rooms anything and a rule may ask for any of them.
        vocabulary = wanted_cf & ROOM_TYPES
        custom = wanted_cf - vocabulary
        names = el.get("connected_rooms")
        if custom and names is None:
            return UNDETERMINED, f"{key}: room names not resolved on element"
        custom_hits = {w for w in custom if any(name_mentions(n, w) for n in names or [])}

        present = {str(t).strip().casefold() for t in types}
        has_unknown = UNKNOWN_ROOM_TYPE in present
        known = present - {UNKNOWN_ROOM_TYPE}
        # Only a VOCABULARY type can hide in an untyped room; a custom label is
        # tested against the name itself, which is always known.
        untyped = f"{key}: a connected room could not be typed"
        could_hide = has_unknown and bool(vocabulary)

        if key == "room_type_any_of":
            if known & vocabulary or custom_hits:
                return MATCH, ""
            return (UNDETERMINED, untyped) if could_hide else (NO_MATCH, "")
        if key == "room_type_all_of":
            if custom - custom_hits:
                return NO_MATCH, ""
            if vocabulary <= known:
                return MATCH, ""
            return (UNDETERMINED, untyped) if could_hide else (NO_MATCH, "")
        # room_type_none_of
        if known & vocabulary or custom_hits:
            return NO_MATCH, ""
        return (UNDETERMINED, untyped) if could_hide else (MATCH, "")

    @staticmethod
    def _apply_name_pattern(value, pattern: str):
        """Derive the comparable string from `value` for field_consistency.

        No pattern -> compare the raw value as-is. With a pattern -> run
        re.search and join whatever capture groups matched (or the whole
        match when the pattern has no groups). Lets a rule pull just the
        code out of a longer Name (e.g. the trailing "14" and prefix "CVO"
        out of "CVO_90cm_FSR_TES_14") before comparing it to a separate
        stored ID field. Returns None when the pattern doesn't match at all,
        which the caller treats as MISSING rather than a false FAIL.
        """
        text = str(value)
        if not pattern:
            return text
        try:
            m = re.search(pattern, text)
        except re.error:
            return None
        if not m:
            return None
        groups = [g for g in m.groups() if g is not None]
        return "".join(groups) if groups else m.group(0)

    def _evaluate_uniqueness_rule(self, item: dict) -> dict:
        """unique_within_scope: flag elements that share a property value
        with another element in the same scope (storey / space / whole
        model) — e.g. two doors on the same floor both coded "1", which
        breaks a downstream O&M database that keys off that code to
        identify one specific object. Unlike every other operator this
        compares elements to EACH OTHER, so it can't reuse the per-element
        loop in _evaluate_rule, which only ever sees one element at a time
        against a fixed threshold.
        """
        elements = item.get("elements", [])
        scope = str(item.get("uniqueness_scope") or "building").strip().lower()

        if not elements:
            return self._result(item, "NO_ELEMENTS", 0, 0, 0, 0, [], [], [])

        def _scope_key(el):
            if scope == "storey":
                return (el.get("storey") or "—",)
            if scope == "space":
                return (el.get("storey") or "—", el.get("space") or "—")
            return ("__building__",)

        buckets: dict[tuple, list[dict]] = {}
        missing_els: list[dict] = []
        for el in elements:
            actual = el.get("actual_value")
            if actual is None:
                missing_els.append(el)
                continue
            key = (_scope_key(el), str(actual).strip().casefold())
            buckets.setdefault(key, []).append(el)

        pass_count = fail_count = 0
        failures: list[dict] = []
        missing_elements: list[dict] = []
        all_elements: list[dict] = []

        for el in missing_els:
            missing_elements.append({
                "element_name": el.get("name", ""),
                "guid": el.get("guid", ""),
                "storey": el.get("storey") or "—",
                "space": el.get("space") or "—",
            })
            all_elements.append(self._entry(el, None, "MISSING", "property not found"))

        scope_label = {"storey": "storey", "space": "storey+space", "building": "model"}.get(
            scope, scope
        )
        for group in buckets.values():
            if len(group) > 1:
                others = len(group) - 1
                for el in group:
                    actual = el.get("actual_value")
                    reason = (
                        f'"{actual}" is shared by {others} other element(s) in the '
                        f"same {scope_label} — values must be unique within scope"
                    )
                    fail_count += 1
                    failures.append(self._failure(el, actual, reason))
                    all_elements.append(self._entry(el, actual, "FAIL", reason))
            else:
                el = group[0]
                actual = el.get("actual_value")
                pass_count += 1
                all_elements.append(self._entry(el, actual, "PASS", ""))

        missing_count = len(missing_els)
        if fail_count > 0:
            status = "FAIL"
        elif missing_count > 0 and pass_count == 0:
            status = "MISSING_DATA"
        elif missing_count > 0:
            status = "PARTIAL"
        else:
            status = "PASS"

        return self._result(item, status, pass_count, fail_count,
                            missing_count, len(elements), failures, missing_elements,
                            all_elements)

    def _compare(self, operator, actual, check_val, val_min, val_max, unit):
        # `_compare` only runs once the caller has already confirmed
        # `actual is not None` (the None case is MISSING_DATA territory,
        # handled before this is called) — so any value reaching here for a
        # "documented" rule already satisfies the check, whatever its type.
        if operator == "documented":
            return True, ""

        # Boolean-aware ==/!= — ifcopenshell returns real Python bool for any
        # IfcBoolean property, but rule check_values are usually authored as
        # text ("TRUE"/"FALSE", any case) straight from spec wording. A literal
        # string match ("True" == "TRUE") fails despite meaning the same thing,
        # so compare as booleans whenever both sides normalize to one — this
        # covers every boolean property/rule, not just one specific case.
        if isinstance(actual, bool) and operator in ("==", "!="):
            check_bool = (
                check_val if isinstance(check_val, bool)
                else _BOOL_ALIASES.get(str(check_val).strip().lower()) if check_val is not None
                else None
            )
            if check_bool is not None:
                ok = (actual == check_bool) if operator == "==" else (actual != check_bool)
                return ok, ("" if ok else f"{actual} fails {operator} {check_val}")

        try:
            a = float(str(actual).replace(",", "").strip())
        except (ValueError, TypeError):
            if operator == "==":
                ok = str(actual) == str(check_val)
            elif operator == "!=":
                ok = str(actual) != str(check_val)
            elif operator == "matches" and check_val:
                try:
                    ok = bool(re.search(str(check_val), str(actual)))
                except re.error:
                    ok = False
            else:
                ok = False
            return ok, ("" if ok else f'"{actual}" fails {operator} "{check_val}"')

        u = f" {unit}" if unit else ""
        try:
            if operator == ">=":
                ok, reason = check_val is not None and a >= check_val, \
                             f"{a}{u} < required {check_val}{u}"
            elif operator == "<=":
                ok, reason = check_val is not None and a <= check_val, \
                             f"{a}{u} > maximum {check_val}{u}"
            elif operator == ">":
                ok, reason = check_val is not None and a > check_val, \
                             f"{a}{u} <= required {check_val}{u}"
            elif operator == "<":
                ok, reason = check_val is not None and a < check_val, \
                             f"{a}{u} >= maximum {check_val}{u}"
            elif operator == "==":
                ok, reason = check_val is not None and a == check_val, \
                             f"{a}{u} != {check_val}{u}"
            elif operator == "!=":
                ok, reason = check_val is not None and a != check_val, \
                             f"{a}{u} equals excluded value {check_val}{u}"
            elif operator == "between":
                ok = val_min is not None and val_max is not None and val_min <= a <= val_max
                reason = f"{a}{u} outside [{val_min}{u} - {val_max}{u}]"
            else:
                ok, reason = True, ""
        except TypeError:
            # check_val/val_min/val_max is a non-numeric string against a
            # numeric actual (e.g. a malformed rule) — ordering operators
            # can't compare mixed types; fail cleanly instead of crashing
            # the whole compliance run.
            ok, reason = False, f"{a}{u} cannot be compared to non-numeric threshold {check_val!r}"

        return ok, ("" if ok else reason)

    @staticmethod
    def _failure(el, actual, reason, scope_notes=None) -> dict:
        return {
            "element_name": el.get("name"),
            "guid": el.get("guid"),
            "storey": el.get("storey") or "—",
            "space": el.get("space") or "—",
            # The rooms the element connects to, when the rule asked about
            # rooms (None otherwise) -- `space` above is only direct IfcSpace
            # containment, which most exporters never write for a door or wall.
            "connected_rooms": el.get("connected_rooms"),
            "connected_room_ids": el.get("connected_room_ids"),
            "connected_room_labels": el.get("connected_room_labels"),
            "room_link_source": el.get("room_link_source"),
            # Why the element was checked although its scope could not be
            # decided (an untyped room, an unresolved link). None when the
            # scope predicate was settled either way. Without this a finding
            # for a room that merely MIGHT be a kitchen reads the same as one
            # for a room known to be.
            "scope_undetermined": scope_notes or None,
            "actual": actual,
            "reason": reason,
            # (x, y, z) mm from Module 2, or None — consumed by Module 5's
            # BCF export to aim the viewpoint camera at the failing element.
            "position_mm": el.get("position_mm"),
            # Geometry-analysis caveats (e.g. a winder stair whose tread
            # depth was measured along the wrong axis) — see Module 2's
            # data_quality_warnings comment for why this rides on every
            # status, not just failures.
            "data_quality_warnings": el.get("data_quality_warnings"),
            # Which resolution pass actually supplied `actual` (authored /
            # derived / type-inherited / alias / fallback / geometry-estimate
            # / unresolved) — see property_confidence.py. Rides on every
            # status for the same reason data_quality_warnings does: a value
            # that looks compliant but came from a geometry guess is exactly
            # what a reviewer needs flagged, not just a failure.
            "property_confidence": classify_property_confidence(el.get("found_pset")),
        }

    @staticmethod
    def _entry(el, actual, status, reason, scope_notes=None) -> dict:
        """Per-element record kept for every evaluated element (pass, fail, or missing)."""
        return {
            "element_name": el.get("name"),
            "guid": el.get("guid"),
            "storey": el.get("storey") or "—",
            "space": el.get("space") or "—",
            "connected_rooms": el.get("connected_rooms"),
            "connected_room_ids": el.get("connected_room_ids"),
            "connected_room_labels": el.get("connected_room_labels"),
            "room_link_source": el.get("room_link_source"),
            "scope_undetermined": scope_notes or None,
            "actual": actual,
            "status": status,
            "reason": reason,
            # (x, y, z) mm from Module 2, or None — carried through so any
            # per-element view built from all_elements (not just failures)
            # can still offer a "View in 3D" link.
            "position_mm": el.get("position_mm"),
            "data_quality_warnings": el.get("data_quality_warnings"),
            "property_confidence": classify_property_confidence(el.get("found_pset")),
        }

    @staticmethod
    def _result(item, status, pass_count, fail_count, missing_count, total, failures,
                missing_elements=None, all_elements=None) -> dict:
        return {
            "rule_id":         item.get("rule_id"),
            "rule_ref":        item.get("rule_ref", ""),
            "rule_desc":       item.get("rule_desc", ""),
            "ruleset_id":      item.get("ruleset_id"),
            "check_category_id": item.get("check_category_id"),
            "source_text":     item.get("source_text"),
            "source_document_id": item.get("source_document_id"),
            "source_page_number": item.get("source_page_number"),
            "target":          item.get("target_ifc_class", ""),
            "property_name":   item.get("property_name", ""),
            "property_set":    item.get("property_set", ""),
            "egress_direction": item.get("egress_direction", "outside"),
            "operator":        item.get("operator", ""),
            "check_value":     item.get("check_value"),
            "value_min":       item.get("value_min"),
            "value_max":       item.get("value_max"),
            "unit":            item.get("unit", ""),
            "severity":        item.get("severity", "mandatory"),
            "status":          status,
            "pass_count":      pass_count,
            "fail_count":      fail_count,
            "missing_count":   missing_count,
            "total_count":     total,
            "failures":        failures,
            "missing_elements": missing_elements or [],
            "all_elements":    all_elements or [],
        }
