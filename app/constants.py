"""Static reference data for BIM-Guard project setup and analysis routing."""

from typing import Any

#: Analysis types a project can be routed to matching rules categories: Arch.
ANALYSIS_TYPES: list[str] = [
    "Arch",
]

#: Defaults matching migration column defaults.
DEFAULT_COUNTRY: str = "UK"
DEFAULT_ANALYSIS_TYPE: str = "Arch"

#: LLM extraction defaults
DEFAULT_LLM_MODEL: str = "openrouter/openai/gpt-5.6-luna-pro"
COMPLIANCE_TEMPERATURE: float = 0.2
MAX_TOKENS_RULE_EXTRACTION: int = 4096

#: Analysis type -> URL slug served by app/routes/analyze_*.py.
ANALYSIS_ROUTES: dict[str, str] = {
    "Arch": "architecture",
    # Legacy aliases
    "Architectural": "architecture",
    "Architecture": "architecture",
}

_ANALYSIS_TYPE_ALIASES: dict[str, set[str]] = {
    "Arch": {"Arch", "Architectural", "Architecture", "arch"},
}


def normalize_analysis_type(analysis_type: str, default: str = "Arch") -> str:
    """Normalize legacy or alias analysis domain string into canonical domain name: Arch."""
    if not analysis_type:
        return default
    s = analysis_type.strip()
    if s in ("Arch", "Architectural", "Architecture", "arch"):
        return "Arch"
    return s

#: Building codes offered by wizard step 3, keyed to the jurisdiction chosen in
#: step 1. A code belongs here once someone has confirmed it governs the
#: jurisdiction it is listed under.
#:
#: ``jurisdictions`` empty means the code applies everywhere and is offered
#: whatever the project's country -- that is how the ISO/IFC fallback reaches
#: the 190-odd jurisdictions with no bundled national ruleset.
#:
#: ``ruleset_id`` names the seeded ruleset the engines actually execute, or is
#: empty where the code is named for the record but has no bundled rules yet.
#: Selecting such a code is still worth recording: it is what the project is
#: judged against, and it is what a later ruleset import will attach to.
BUILDING_CODES: list[dict[str, Any]] = [
    {
        "id": "OBC-PART9",
        "name": "Ontario Building Code Part 9",
        "jurisdictions": ["Canada"],
        "description": "Housing and small buildings: stairs, egress, guards, fire separation.",
        "ruleset_id": "BUILDING-CODE-PART9",
    },
    {
        "id": "OBC-PART9-EXT",
        "name": "Ontario Building Code Part 9 (extended QA)",
        "jurisdictions": ["Canada"],
        "description": "Part 9 plus the BIM-Guard model-quality checks on required properties.",
        "ruleset_id": "BUILDING-CODE-PART9-EXT",
    },
    {
        "id": "NBC-2020",
        "name": "National Building Code of Canada 2020",
        "jurisdictions": ["Canada"],
        "description": "Federal model code applied where a province has not published its own.",
        "ruleset_id": "",
    },
    {
        "id": "UK-PART-B",
        "name": "Building Regulations Part B (Fire Safety)",
        "jurisdictions": ["United Kingdom"],
        "description": "Means of warning and escape, internal and external fire spread.",
        "ruleset_id": "",
    },
    {
        "id": "UK-PART-M",
        "name": "Building Regulations Part M (Access and Use)",
        "jurisdictions": ["United Kingdom"],
        "description": "Accessible approach, entrance doors, sanitary accommodation.",
        "ruleset_id": "",
    },
    {
        "id": "IBC",
        "name": "International Building Code (IBC)",
        "jurisdictions": ["United States"],
        "description": "Model code adopted, with amendments, by most US jurisdictions.",
        "ruleset_id": "",
    },
    {
        "id": "NFPA-101",
        "name": "NFPA 101 Life Safety Code",
        "jurisdictions": ["United States"],
        "description": "Egress capacity, travel distance, and occupancy life-safety provisions.",
        "ruleset_id": "",
    },
    {
        "id": "ISO-IFC-INTL",
        "name": "ISO / IFC international standards",
        "jurisdictions": [],
        "description": "Fallback where no national ruleset is bundled: the engines apply the ISO and IFC provisions.",
        "ruleset_id": "",
    },
]


def building_codes_for(country: str | None = None) -> list[dict[str, Any]]:
    """Return the building codes offered for ``country``.

    Args:
        country: Jurisdiction name as it appears in :data:`COUNTRIES`. ``None``
            or blank returns the whole catalog, which is what the wizard's
            options endpoint serves so the client can re-filter as the user
            changes jurisdiction without a round trip.

    Returns:
        The codes scoped to that jurisdiction, plus the codes that apply
        everywhere. Never empty: the ISO/IFC fallback is offered even for a
        jurisdiction with no bundled national code.
    """
    if not country or not country.strip():
        return list(BUILDING_CODES)
    name = country.strip()
    return [
        code
        for code in BUILDING_CODES
        if not code["jurisdictions"] or name in code["jurisdictions"]
    ]


#: Building types offered by the project setup wizard.
PROJECT_TYPES: list[str] = [
    "RESIDENTIAL",
    "COMMERCIAL",
    "MEDICAL",
    "EDUCATIONAL",
    "INDUSTRIAL",
    "AGRICULTURAL",
    "GOVERNMENTAL",
    "MILITARY",
    "PARKING",
    "RELIGIOUS",
    "TRANSPORT",
    "RECREATIONAL",
    "INFRASTRUCTURE",
]

#: Countries offered by the wizard (199, alphabetical).
COUNTRIES: list[str] = [
    "Afghanistan",
    "Albania",
    "Algeria",
    "Andorra",
    "Angola",
    "Antigua and Barbuda",
    "Argentina",
    "Armenia",
    "Australia",
    "Austria",
    "Azerbaijan",
    "Bahamas",
    "Bahrain",
    "Bangladesh",
    "Barbados",
    "Belarus",
    "Belgium",
    "Belize",
    "Benin",
    "Bhutan",
    "Bolivia",
    "Bosnia and Herzegovina",
    "Botswana",
    "Brazil",
    "Brunei",
    "Bulgaria",
    "Burkina Faso",
    "Burundi",
    "Cabo Verde",
    "Cambodia",
    "Cameroon",
    "Canada",
    "Central African Republic",
    "Chad",
    "Chile",
    "China",
    "Colombia",
    "Comoros",
    "Congo (Brazzaville)",
    "Congo (Kinshasa)",
    "Costa Rica",
    "Croatia",
    "Cuba",
    "Cyprus",
    "Czechia",
    "Côte d'Ivoire",
    "Denmark",
    "Djibouti",
    "Dominica",
    "Dominican Republic",
    "Ecuador",
    "Egypt",
    "El Salvador",
    "Equatorial Guinea",
    "Eritrea",
    "Estonia",
    "Eswatini",
    "Ethiopia",
    "Fiji",
    "Finland",
    "France",
    "Gabon",
    "Gambia",
    "Georgia",
    "Germany",
    "Ghana",
    "Greece",
    "Grenada",
    "Guatemala",
    "Guinea",
    "Guinea-Bissau",
    "Guyana",
    "Haiti",
    "Honduras",
    "Hong Kong SAR",
    "Hungary",
    "Iceland",
    "India",
    "Indonesia",
    "Iran",
    "Iraq",
    "Ireland",
    "Israel",
    "Italy",
    "Jamaica",
    "Japan",
    "Jordan",
    "Kazakhstan",
    "Kenya",
    "Kiribati",
    "Kosovo",
    "Kuwait",
    "Kyrgyzstan",
    "Laos",
    "Latvia",
    "Lebanon",
    "Lesotho",
    "Liberia",
    "Libya",
    "Liechtenstein",
    "Lithuania",
    "Luxembourg",
    "Macao SAR",
    "Madagascar",
    "Malawi",
    "Malaysia",
    "Maldives",
    "Mali",
    "Malta",
    "Marshall Islands",
    "Mauritania",
    "Mauritius",
    "Mexico",
    "Micronesia",
    "Moldova",
    "Monaco",
    "Mongolia",
    "Montenegro",
    "Morocco",
    "Mozambique",
    "Myanmar",
    "Namibia",
    "Nauru",
    "Nepal",
    "Netherlands",
    "New Zealand",
    "Nicaragua",
    "Niger",
    "Nigeria",
    "North Korea",
    "North Macedonia",
    "Norway",
    "Oman",
    "Pakistan",
    "Palau",
    "Palestine",
    "Panama",
    "Papua New Guinea",
    "Paraguay",
    "Peru",
    "Philippines",
    "Poland",
    "Portugal",
    "Qatar",
    "Romania",
    "Russia",
    "Rwanda",
    "Saint Kitts and Nevis",
    "Saint Lucia",
    "Saint Vincent and the Grenadines",
    "Samoa",
    "San Marino",
    "Sao Tome and Principe",
    "Saudi Arabia",
    "Senegal",
    "Serbia",
    "Seychelles",
    "Sierra Leone",
    "Singapore",
    "Slovakia",
    "Slovenia",
    "Solomon Islands",
    "Somalia",
    "South Africa",
    "South Korea",
    "South Sudan",
    "Spain",
    "Sri Lanka",
    "Sudan",
    "Suriname",
    "Sweden",
    "Switzerland",
    "Syria",
    "Taiwan",
    "Tajikistan",
    "Tanzania",
    "Thailand",
    "Timor-Leste",
    "Togo",
    "Tonga",
    "Trinidad and Tobago",
    "Tunisia",
    "Turkey",
    "Turkmenistan",
    "Tuvalu",
    "Uganda",
    "Ukraine",
    "United Arab Emirates",
    "United Kingdom",
    "United States",
    "Uruguay",
    "Uzbekistan",
    "Vanuatu",
    "Vatican City",
    "Venezuela",
    "Vietnam",
    "Yemen",
    "Zambia",
    "Zimbabwe",
]

#: Normative references named in exported reports.
STANDARD_REFERENCES: list[dict[str, Any]] = [
    {
        "id": "iso-19650",
        "name": "ISO 19650-1/2/3/6",
        "domain": "BIM Information Management",
        "description": "BIM information management, IFC property set framework, data exchange",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "iso-16739",
        "name": "ISO 16739-1:2024",
        "domain": "BIM Information Management",
        "description": "Industry Foundation Classes (IFC) specification, open BIM standard",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "bcf-2-1",
        "name": "buildingSMART BCF 2.1",
        "domain": "BIM Information Management",
        "description": "BIM Collaboration Format for issue tracking, viewpoints, markup",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "ids-1-0",
        "name": "IDS v1.0 (buildingSMART)",
        "domain": "BIM Information Management",
        "description": "Information Delivery Specification, data requirements definition (1 June 2024)",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "bimforum-lod-25",
        "name": "BIMForum LOD Specification 2025",
        "domain": "BIM Information Management",
        "description": "Level of Development (LOD) definitions, model maturity levels",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "building-safety-22",
        "name": "Building Safety Act 2022",
        "domain": "Building Safety & Compliance",
        "description": "Golden Thread requirements for higher-risk buildings, compliance tracking",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "eu-ai-act",
        "name": "EU AI Act",
        "domain": "Regulatory / AI Governance",
        "description": "AI system governance, transparency, risk management in automated decisions",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "nist-ai-rmf",
        "name": "NIST AI Risk Management Framework 1.0",
        "domain": "Regulatory / AI Governance",
        "description": "AI risk assessment, mitigation strategies, governance",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "cbc-2024",
        "name": "California Building Code 2024",
        "domain": "Regional Building Code",
        "description": "US state building standard, structural and MEP requirements (California)",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "nbc-2020",
        "name": "National Building Code 2020",
        "domain": "Regional Building Code",
        "description": "Canadian building standard, structural and MEP requirements",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
    {
        "id": "cibse-tm13",
        "name": "CIBSE TM13",
        "domain": "Thermal & Environmental",
        "description": "Thermal analysis, environmental design guidance for MEP systems",
        "source": "notebook",
        "applicable_to": ["Architecture"],
    },
]
