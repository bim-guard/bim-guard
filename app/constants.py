"""Static reference data for BIM-Guard project setup and analysis routing."""

#: Analysis types a project can be routed to matching rules categories: Arch.
ANALYSIS_TYPES = ("Arch",)

#: LLM extraction defaults
DEFAULT_LLM_MODEL: str = "openrouter/openai/gpt-5.6-luna-pro"


def normalize_analysis_type(analysis_type: str, default: str = "Arch") -> str:
    """Normalize legacy or alias analysis domain string into canonical domain name: Arch."""
    if not analysis_type:
        return default
    s = analysis_type.strip()
    if s in ("Arch", "Architectural", "Architecture", "arch"):
        return "Arch"
    return s
