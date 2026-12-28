from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LLMTask:
    key: str
    """Stable, persisted discriminator (e.g. "rule_extraction")."""

    label: str
    description: str = ""


LLM_TASKS: list[LLMTask] = [
    LLMTask(
        key="rule_extraction",
        label="Rule Extraction",
        description="Drafting compliance rules from uploaded documents (Rule Extraction Studio).",
    ),
    LLMTask(
        key="document_qa",
        label="Digital Inspector Q&A",
        description="Natural-language Q&A over a project's analysis results.",
    ),
]
