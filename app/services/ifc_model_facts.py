"""What a model contains, for the agent CLI. See spec 10, U14."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import ifcopenshell

from app.services.file_checks import check_file, messages, unpacked_model


@dataclass(frozen=True)
class ModelFacts:
    """A model's schema, its building elements by type, and what is wrong with it."""

    schema: str
    element_counts: dict[str, int]
    warnings: list[str]


def read_model_facts(path: str | Path) -> ModelFacts:
    """Read a model from disk, after the same checks as an upload.

    Raises:
        FileRejected: if the file would be refused as an upload.
    """
    path = Path(path)
    name, report = check_file(path, path.name)
    if report is None:
        warnings = ["This model could not be validated."]
    else:
        warnings = messages(report, "error", "warning")
    with unpacked_model(path, name) as model_path:
        model = ifcopenshell.open(str(model_path))
        # IfcElement covers walls, doors, slabs, furniture and services alike.
        counts = Counter(element.is_a() for element in model.by_type("IfcElement"))
    return ModelFacts(model.schema, dict(counts.most_common()), warnings)
